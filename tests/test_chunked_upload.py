"""
Android (React Native) uploads photos as chunked multipart bodies without Content-Length.
These tests send exactly that over a real HTTP connection and check the photo is stored.
"""
import http.client
import io
import json
import uuid
from datetime import date
from urllib.parse import urlparse

import pytest
from django.contrib.sessions.backends.db import SessionStore
from PIL import Image

import config.wsgi  # noqa: F401  installs the dev-server chunked support
from accounts.mobile_auth import issue_mobile_access_token
from config.chunked_requests import ChunkedRequestMiddleware
from samples.models import Sample, SampleStatus
from tests.test_phase2_comprehensive import phase2_test_env  # noqa: F401  (fixture)


def _jpeg_bytes(size=(1600, 1200)) -> bytes:
    buf = io.BytesIO()
    Image.effect_noise(size, 80).convert('RGB').save(buf, 'JPEG', quality=80)
    return buf.getvalue()


def _multipart(fields: dict, file_field: str, filename: str, content: bytes):
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f'Content-Type: image/jpeg\r\n\r\n'.encode() + content + b'\r\n'
    )
    parts.append(f'--{boundary}--\r\n'.encode())
    return boundary, b''.join(parts)


def _bearer_for(user) -> str:
    session = SessionStore()
    session['_auth_user_id'] = str(user.pk)
    session['_auth_user_backend'] = 'django.contrib.auth.backends.ModelBackend'
    session.create()
    return issue_mobile_access_token(user, session.session_key)


@pytest.mark.django_db(transaction=True)
def test_android_style_chunked_photo_upload_over_http(phase2_test_env, live_server, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    settings.ALLOWED_HOSTS = ['*']
    env = phase2_test_env
    sample = Sample.objects.create(
        sample_code='CHUNK-1', material_lot=env['lot'], current_facility=env['facility'],
        quantity_bricks=1, sampling_date=date(2026, 3, 1), sampled_by='x', status=SampleStatus.RECEIVED,
    )
    boundary, body = _multipart({'caption': 'Mobile intake capture (INTACT)'}, 'image', 'sample_1.jpg', _jpeg_bytes())

    url = urlparse(live_server.url)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
    pieces = (body[i:i + 8192] for i in range(0, len(body), 8192))  # iterable -> chunked, no Content-Length
    conn.request(
        'POST', f'/api/v1/samples/samples/{sample.id}/photos/', body=pieces, encode_chunked=True,
        headers={
            'Authorization': f'Bearer {_bearer_for(env["clerk"])}',
            'Content-Type': f'multipart/form-data; boundary={boundary}',
            'Transfer-Encoding': 'chunked',
        },
    )
    res = conn.getresponse()
    payload = res.read()
    conn.close()

    assert res.status == 201, payload
    assert sample.photos.count() == 1
    assert json.loads(payload)['caption'] == 'Mobile intake capture (INTACT)'


def _call(app, environ):
    captured = {}

    def start_response(status, headers):
        captured['status'] = status

    body = b''.join(app(environ, start_response))
    return captured.get('status'), body


def _echo_app(environ, start_response):
    length = int(environ.get('CONTENT_LENGTH') or 0)
    data = environ['wsgi.input'].read(length)
    start_response('200 OK', [])
    return [data]


def test_production_server_path_decoded_input():
    """gunicorn/uWSGI already de-chunk the stream but leave Content-Length unset."""
    environ = {
        'HTTP_TRANSFER_ENCODING': 'chunked', 'wsgi.input_terminated': True,
        'wsgi.input': io.BytesIO(b'hello photo'),
    }
    status, body = _call(ChunkedRequestMiddleware(_echo_app), environ)
    assert status == '200 OK' and body == b'hello photo'


def test_raw_chunked_stream_is_decoded():
    raw = b'5\r\nhello\r\n6\r\n photo\r\n0\r\n\r\n'
    environ = {'HTTP_TRANSFER_ENCODING': 'chunked', 'wsgi.input': io.BytesIO(raw)}
    status, body = _call(ChunkedRequestMiddleware(_echo_app), environ)
    assert status == '200 OK' and body == b'hello photo'


def test_normal_requests_are_untouched():
    environ = {'CONTENT_LENGTH': '5', 'wsgi.input': io.BytesIO(b'abcde')}
    status, body = _call(ChunkedRequestMiddleware(_echo_app), environ)
    assert status == '200 OK' and body == b'abcde'


def test_oversized_chunked_body_is_rejected(monkeypatch):
    import config.chunked_requests as cr
    monkeypatch.setattr(cr, 'MAX_CHUNKED_BODY_BYTES', 4)
    environ = {'HTTP_TRANSFER_ENCODING': 'chunked', 'wsgi.input': io.BytesIO(b'a\r\n0123456789\r\n0\r\n\r\n')}
    status, _ = _call(ChunkedRequestMiddleware(_echo_app), environ)
    assert status.startswith('413')

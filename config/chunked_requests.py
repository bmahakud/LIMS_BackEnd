"""
Support for request bodies sent with "Transfer-Encoding: chunked" (no Content-Length).

Why: the Android app (React Native / Expo) uploads photo files as chunked multipart
bodies. Django only reads a body when Content-Length is present, so it saw an empty
upload, rejected it before reading, and the phone saw the connection drop
("Broken pipe" in the server log, "Saved Offline" on the phone).

This module turns a chunked body into a normal one (with Content-Length) before Django
sees it:
- install_dev_server_support(): for `manage.py runserver`, whose handler discards
  bodies without Content-Length before any WSGI code runs.
- ChunkedRequestMiddleware: for production WSGI servers (gunicorn, uWSGI ...).

Requests that already have Content-Length (all browsers, the web app) are untouched.
"""
import io

MAX_CHUNKED_BODY_BYTES = 30 * 1024 * 1024  # 30 MB, generous for phone photos
_ERROR_KEY = 'lims.chunked_body_error'


class _BodyTooLarge(Exception):
    pass


def _is_chunked(environ) -> bool:
    return (
        'chunked' in environ.get('HTTP_TRANSFER_ENCODING', '').lower()
        and not environ.get('CONTENT_LENGTH')
    )


def _decode_chunked(stream, limit: int) -> bytes:
    body = bytearray()
    while True:
        line = stream.readline(1024)
        if not line:
            raise ValueError('Incomplete chunked body')
        size = int(line.split(b';', 1)[0].strip() or b'0', 16)
        if size == 0:
            while True:  # optional trailer headers, then a blank line
                trailer = stream.readline(1024)
                if not trailer or trailer in (b'\r\n', b'\n'):
                    break
            return bytes(body)
        if len(body) + size > limit:
            raise _BodyTooLarge()
        remaining = size
        while remaining:
            piece = stream.read(remaining)
            if not piece:
                raise ValueError('Incomplete chunked body')
            body += piece
            remaining -= len(piece)
        stream.read(2)  # CRLF after each chunk


def _read_all(stream, limit: int) -> bytes:
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise _BodyTooLarge()
    return data


def _normalise(environ, stream, already_decoded: bool):
    """Replace a chunked body with a buffered body + Content-Length. Returns the new stream."""
    try:
        body = _read_all(stream, MAX_CHUNKED_BODY_BYTES) if already_decoded else _decode_chunked(
            stream, MAX_CHUNKED_BODY_BYTES
        )
    except _BodyTooLarge:
        environ[_ERROR_KEY] = 413
        body = b''
    except (ValueError, OSError):
        environ[_ERROR_KEY] = 400
        body = b''
    environ['CONTENT_LENGTH'] = str(len(body))
    environ.pop('HTTP_TRANSFER_ENCODING', None)
    return io.BytesIO(body)


class ChunkedRequestMiddleware:
    """WSGI wrapper used in config/wsgi.py."""

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        if _is_chunked(environ):
            environ['wsgi.input'] = _normalise(
                environ, environ['wsgi.input'], already_decoded=bool(environ.get('wsgi.input_terminated'))
            )
        error = environ.get(_ERROR_KEY)
        if error:
            status = '413 Request Entity Too Large' if error == 413 else '400 Bad Request'
            message = b'{"detail": "Upload too large."}' if error == 413 else b'{"detail": "Malformed chunked upload."}'
            start_response(status, [('Content-Type', 'application/json'), ('Content-Length', str(len(message)))])
            return [message]
        return self.app(environ, start_response)


def install_dev_server_support() -> None:
    """Let `manage.py runserver` accept chunked bodies (it drops them otherwise)."""
    from django.core.servers import basehttp

    if getattr(basehttp.ServerHandler, '_lims_chunked_support', False):
        return

    base_handler = basehttp.ServerHandler

    class ChunkedAwareServerHandler(base_handler):
        _lims_chunked_support = True

        def __init__(self, stdin, stdout, stderr, environ, **kwargs):
            if _is_chunked(environ):
                stdin = _normalise(environ, stdin, already_decoded=False)
            super().__init__(stdin, stdout, stderr, environ, **kwargs)

    basehttp.ServerHandler = ChunkedAwareServerHandler

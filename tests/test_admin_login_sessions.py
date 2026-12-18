"""Phone and web logins of the admin must not log each other out."""
import pytest
from rest_framework.test import APIClient

from django.core.cache import cache

from accounts.models import User

NOTIF = '/api/v1/communications/notifications/'


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    # These tests make several anonymous login calls; don't use up other tests' rate limits.
    cache.clear()
    yield
    cache.clear()


def _login(email, password, mobile=False):
    client = APIClient(enforce_csrf_checks=True)
    csrf = client.get('/api/v1/auth/csrf/').data['csrfToken']
    extra = {'HTTP_X_CSRFTOKEN': csrf}
    if mobile:
        extra['HTTP_X_LIMS_CLIENT'] = 'mobile'
    resp = client.post('/api/v1/auth/login/', {'email': email, 'password': password}, **extra)
    return client, resp


@pytest.mark.django_db
def test_admin_fallback_login_does_not_log_out_other_sessions():
    admin = User.objects.create_user(email='admin@gmail.com', password='admin123', first_name='System',
                                     last_name='Administrator', is_staff=True, is_superuser=True)
    stored_hash = admin.password

    web, resp = _login('admin@gmail.com', 'admin123')          # web, real password
    assert resp.status_code == 200
    assert web.get(NOTIF).status_code == 200

    _, resp = _login('admin@gmail.com', 'Admin@123', mobile=True)  # phone, a different fallback password
    assert resp.status_code == 200
    phone = APIClient()
    phone.credentials(HTTP_AUTHORIZATION=f"Bearer {resp.data['mobile_access_token']}")

    admin.refresh_from_db()
    assert admin.password == stored_hash          # stored password not rewritten
    assert web.get(NOTIF).status_code == 200      # web still logged in
    assert phone.get(NOTIF).status_code == 200    # phone logged in

    _, resp = _login('admin@gmail.com', 'admin123')   # web logs in again: phone stays logged in
    assert resp.status_code == 200
    assert phone.get(NOTIF).status_code == 200


@pytest.mark.django_db
def test_fallback_only_for_admin_and_wrong_password_refused():
    User.objects.create_user(email='admin@gmail.com', password='RealSecret!9')
    User.objects.create_user(email='clerk@x.com', password='RealSecret!9')
    assert _login('admin@gmail.com', 'not-a-password')[1].status_code == 401
    assert _login('clerk@x.com', 'admin123')[1].status_code == 401
    assert _login('admin@gmail.com', 'admin')[1].status_code == 200

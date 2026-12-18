"""Checks that matter once the LIMS is on the internet for the published Android app."""
import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from accounts.models import User


@pytest.mark.django_db
def test_easy_admin_passwords_do_not_work_on_a_live_server(settings):
    cache.clear()
    settings.ADMIN_FALLBACK_ENABLED = False
    User.objects.create_user(email='admin@gmail.com', password='Real-Strong-Pass-77', first_name='A', last_name='B')
    url = '/api/v1/auth/login/'
    for guess in ('admin', 'password', 'admin123'):
        assert APIClient().post(url, {'email': 'admin@gmail.com', 'password': guess}).status_code == 401
    assert APIClient().post(url, {'email': 'admin@gmail.com', 'password': 'Real-Strong-Pass-77'}).status_code == 200
    cache.clear()


def test_easy_admin_passwords_are_off_by_default():
    from config.settings import base
    assert base.ADMIN_FALLBACK_ENABLED is False


def test_privacy_policy_is_public(client, settings):
    settings.PRIVACY_CONTACT_EMAIL = 'privacy@example.com'
    response = client.get('/api/v1/privacy-policy/')
    assert response.status_code == 200
    assert b'privacy@example.com' in response.content

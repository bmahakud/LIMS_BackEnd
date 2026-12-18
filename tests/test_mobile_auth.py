import pytest
from rest_framework import status
from rest_framework.test import APIClient

from accounts.models import User


@pytest.mark.django_db
def test_mobile_bearer_login_and_logout():
    user = User.objects.create_user(
        email='mobile.scan@danieli-corus.com',
        password='StrongMobilePassword123!',
        first_name='Mobile',
        last_name='Tester',
    )
    login_client = APIClient(enforce_csrf_checks=True)
    csrf = login_client.get('/api/v1/auth/csrf/')
    login = login_client.post(
        '/api/v1/auth/login/',
        {'email': user.email, 'password': 'StrongMobilePassword123!'},
        HTTP_X_CSRFTOKEN=csrf.data['csrfToken'],
        HTTP_X_LIMS_CLIENT='mobile',
    )

    assert login.status_code == status.HTTP_200_OK
    token = login.data['mobile_access_token']

    mobile_client = APIClient()
    mobile_client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
    logout = mobile_client.post('/api/v1/auth/mobile-logout/')
    assert logout.status_code == status.HTTP_200_OK
    assert mobile_client.post('/api/v1/auth/mobile-logout/').status_code == status.HTTP_403_FORBIDDEN

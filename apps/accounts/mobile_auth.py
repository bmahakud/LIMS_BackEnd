from django.contrib.auth import get_user_model
from django.conf import settings
from django.core import signing
from django.utils.module_loading import import_string
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed


class MobileTokenAuthentication(BaseAuthentication):
    """Short-lived bearer authentication for native clients without cookie jars."""

    token_salt = 'lims.mobile-access'
    token_lifetime_seconds = 8 * 60 * 60
    session_store_class = import_string(f'{settings.SESSION_ENGINE}.SessionStore')

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != b'bearer':
            return None
        if len(parts) != 2:
            raise AuthenticationFailed('Invalid mobile authorization header.')

        try:
            payload = signing.loads(
                parts[1].decode('utf-8'),
                salt=self.token_salt,
                max_age=self.token_lifetime_seconds,
            )
            user_id = payload['user_id']
            session_key = payload['session_key']
            session_data = self.session_store_class(session_key).load()
            if str(session_data.get('_auth_user_id')) != str(user_id):
                raise AuthenticationFailed('Mobile session is invalid or expired.')
            user = get_user_model().objects.get(pk=user_id, is_active=True)
        except (UnicodeDecodeError, signing.BadSignature, signing.SignatureExpired,
                KeyError, TypeError, ValueError, get_user_model().DoesNotExist):
            raise AuthenticationFailed('Mobile session is invalid or expired.')

        return user, {'session_key': session_key}


class MobileBearerAuthenticationMixin:
    """Enable bearer auth only when a native client explicitly sends a bearer token."""

    def get_authenticators(self):
        # self.request is None while drf-spectacular builds the OpenAPI schema.
        request = getattr(self, 'request', None)
        authorization = request.headers.get('Authorization', '') if request is not None else ''
        if authorization.lower().startswith('bearer '):
            return [MobileTokenAuthentication()]
        return super().get_authenticators()

def issue_mobile_access_token(user, session_key):
    return signing.dumps(
        {
            'user_id': str(user.pk),
            'session_key': session_key,
        },
        salt=MobileTokenAuthentication.token_salt,
    )


def revoke_mobile_access_token(auth_data):
    session_key = (auth_data or {}).get('session_key')
    if session_key:
        MobileTokenAuthentication.session_store_class(session_key).flush()

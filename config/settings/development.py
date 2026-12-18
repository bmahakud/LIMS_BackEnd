from .base import *

DEBUG = True
ALLOWED_HOSTS = ['localhost', '127.0.0.1', 'testserver', '192.168.0.148', '10.0.2.2']

CORS_ALLOW_ALL_ORIGINS = True

# Keeps the local admin login as it was. Never enable this on a live server.
ADMIN_FALLBACK_ENABLED = True

# Relax password validation for local laboratory & development operations (min 8 chars, allows testing passwords)
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {
            'min_length': 8,
        }
    },
]

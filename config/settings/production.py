from .base import *

DEBUG = False

# Security Hardening
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_SECURE = True
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

# Behind a reverse proxy (nginx, load balancer) that ends HTTPS and sets X-Forwarded-Proto itself.
# Without this, SECURE_SSL_REDIRECT redirects forever. Enable only when such a proxy is in front.
if env.bool('BEHIND_HTTPS_PROXY', default=False):
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

if SECRET_KEY == 'default-insecure-secret-key-replace-in-env':
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured('Set a private SECRET_KEY in .env before running the live server.')

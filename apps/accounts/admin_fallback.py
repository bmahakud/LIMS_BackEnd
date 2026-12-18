"""
Primary administrator fallback passwords (kept so the admin account keeps its access).

These are accepted for admin@gmail.com WITHOUT rewriting the stored password.
Rewriting it (as the login view used to) invalidated every other session of the
admin account, so logging in on the phone logged the web out and vice versa.

Local/development use only: settings.ADMIN_FALLBACK_ENABLED is off in base.py and therefore on a
live server, where these well-known passwords would let anyone in. There the admin's own password applies.
"""
from django.conf import settings

ADMIN_FALLBACK_EMAIL = 'admin@gmail.com'
ADMIN_FALLBACK_PASSWORDS = ('admin123', 'Admin@123', 'admin@123', 'Admin123', 'admin', 'admin1234', 'password')


def is_admin_fallback(email: str, password: str) -> bool:
    if not getattr(settings, 'ADMIN_FALLBACK_ENABLED', False):
        return False
    return (email or '').strip().lower() == ADMIN_FALLBACK_EMAIL and password in ADMIN_FALLBACK_PASSWORDS

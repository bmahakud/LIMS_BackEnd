"""
Vendor password reset by one-time link.

The link is signed, expires, and carries a fingerprint of the current password, so it stops working as soon as
the password changes (one-time use) and nothing secret has to be stored. DC staff never learn the password.
"""
import logging
import threading
import time

from django.conf import settings
from django.core import signing
from django.core.mail import send_mail

logger = logging.getLogger(__name__)

RESET_SALT = 'lims.vendor-password-reset'
SELF_SERVICE_SECONDS = 60 * 60           # "Forgot password?" link: 1 hour
STAFF_LINK_SECONDS = 24 * 60 * 60        # link issued by Danieli Corus: 24 hours


def email_ready() -> bool:
    """True only when a real mail server is configured. We never pretend an email was sent."""
    return bool(getattr(settings, 'EMAIL_DELIVERY_ENABLED', False) and getattr(settings, 'EMAIL_HOST', ''))


def make_reset_link(vendor, lifetime: int) -> str:
    token = signing.dumps(
        {'v': str(vendor.id), 'f': vendor.portal_password_fingerprint, 'exp': int(time.time()) + lifetime},
        salt=RESET_SALT)
    # After '#', so the token never reaches web-server logs or Referer headers. The address comes from settings,
    # never from the request, so a forged Host header cannot redirect the link.
    return f"{settings.FRONTEND_URL.rstrip('/')}/vendor/reset-password#{token}"


def vendor_from_reset_token(token: str, lock: bool = False):
    from .models import Vendor
    try:
        data = signing.loads(token or '', salt=RESET_SALT)
    except signing.BadSignature:
        return None
    if data.get('exp', 0) < time.time():
        return None
    qs = Vendor.objects.select_for_update() if lock else Vendor.objects.select_related('organization')
    vendor = qs.filter(id=data.get('v')).first()
    if vendor is None or data.get('f') != vendor.portal_password_fingerprint:
        return None
    return vendor


def send_vendor_email(to: str, subject: str, body: str) -> bool:
    """Sends now; returns whether the mail server accepted it."""
    if not email_ready() or not to:
        return False
    try:
        return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [to]) == 1
    except Exception as exc:
        logger.error("Vendor email could not be sent: %s", exc)
        return False


def send_vendor_email_later(to: str, subject: str, body: str) -> None:
    """Sends in the background, so response time does not reveal whether an account exists."""
    if not email_ready() or not to:
        return
    if getattr(settings, 'EMAIL_SEND_IN_BACKGROUND', True):
        threading.Thread(target=send_vendor_email, args=(to, subject, body), daemon=True).start()
    else:
        send_vendor_email(to, subject, body)


def reset_email(vendor, link: str, hours: int, by_staff: bool):
    reason = ('Danieli Corus has sent you this link to set your vendor portal password.' if by_staff
              else 'We received a request to reset the password of your vendor portal account.')
    body = (
        f"Dear {vendor.contact_person or vendor.organization.name},\n\n"
        f"{reason}\n\n"
        f"Vendor code: {vendor.vendor_code}\n"
        f"Choose your own password here:\n{link}\n\n"
        f"The link works once and expires in {hours} hour{'s' if hours != 1 else ''}. "
        "Danieli Corus will never ask you for your password.\n\n"
        "If you did not expect this email, you can ignore it: your current password has not been changed by it.\n\n"
        "Danieli Corus India - Refractory Testing Laboratory"
    )
    return 'Set your Danieli Corus vendor portal password', body


def notify_password_changed(vendor) -> None:
    send_vendor_email_later(
        vendor.contact_email, 'Your vendor portal password was changed',
        f"Dear {vendor.contact_person or vendor.organization.name},\n\n"
        f"The password for vendor portal account {vendor.vendor_code} was changed.\n\n"
        "If this was not you, contact Danieli Corus immediately.\n\n"
        "Danieli Corus India - Refractory Testing Laboratory")

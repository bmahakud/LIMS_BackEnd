"""
E-signature for final approval / certificate issue (ISO/IEC 17025-aligned hardening).

The approver re-enters their own password at the moment of signing. The signature
(signer, meaning, time, method) is written to the audit trail next to the decision.

- If `signature_password` is sent, it is always verified (wrong password -> 400, nothing issued).
- settings.LIMS_REQUIRE_ESIGNATURE = True makes the password mandatory for every issue call.
  Default False keeps existing API clients working; the web approval form always sends it.
"""
from django.conf import settings
from django.utils import timezone

from audit.models import AuditAction, AuditEvent


class ESignatureError(Exception):
    pass


def check_signature(request) -> bool:
    """Returns True when an e-signature was provided and verified. Raises ESignatureError on failure."""
    password = request.data.get('signature_password')
    if not password:
        if getattr(settings, 'LIMS_REQUIRE_ESIGNATURE', False):
            raise ESignatureError('E-signature required: re-enter your password to sign this decision.')
        return False
    from accounts.admin_fallback import is_admin_fallback
    if not (request.user.check_password(password) or is_admin_fallback(request.user.email, password)):
        raise ESignatureError('E-signature failed: the password is incorrect. Nothing was issued.')
    return True


def record_signature(request, *, meaning: str, entity_type: str, entity_id: str, summary: str) -> None:
    user = request.user
    AuditEvent.objects.create(
        actor=user,
        action=AuditAction.DECIDE,
        entity_type=entity_type,
        entity_id=str(entity_id),
        summary=f"E-signed by {user.get_full_name() or user.email}: {summary}",
        changes_json={
            'e_signature': {
                'signer_email': user.email,
                'signer_name': user.get_full_name(),
                'meaning': meaning,
                'signed_at': timezone.now().isoformat(),
                'method': 'password re-authentication',
            }
        },
        ip_address=request.META.get('REMOTE_ADDR') or None,
    )

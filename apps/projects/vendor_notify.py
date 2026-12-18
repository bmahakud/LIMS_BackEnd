"""Portal notifications for vendors. Never raises: a notification problem must not break lab work."""
import logging

logger = logging.getLogger(__name__)


def notify_vendor(*, vendor=None, sample=None, title: str, message: str = '') -> None:
    try:
        from django.db import transaction
        from .models import VendorNotification

        if vendor is None and sample is not None:
            lot = getattr(sample, 'material_lot', None)
            vendor = getattr(lot, 'vendor', None) if lot else None
        if vendor is None:
            return
        with transaction.atomic():
            VendorNotification.objects.create(vendor=vendor, sample=sample, title=title[:200], message=message)
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Vendor notification failed (%s): %s", title, exc)

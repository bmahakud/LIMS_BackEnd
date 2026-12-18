"""
Equipment timers: alerts when a drying, firing or mixing time is reached.

There is no background worker in this LIMS, so due timers are checked whenever someone's web page
or phone app asks for alerts (every 20 s while either is open), and by `manage.py check_equipment_timers`,
which can run from cron every minute on the server. A timer alerts exactly once.
"""
import logging

from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


def fire_due_timers(now=None) -> int:
    from communications.models import Notification, NotificationEventType
    from .models import EquipmentTimer, TimerStatus

    now = now or timezone.now()
    fired = 0
    due = EquipmentTimer.objects.filter(status=TimerStatus.RUNNING, notified_at__isnull=True, ends_at__lte=now)
    for timer in due.select_related('instrument', 'sample', 'started_by')[:200]:
        with transaction.atomic():
            # Claim the timer first: two requests at the same moment must not both alert.
            if not EquipmentTimer.objects.filter(pk=timer.pk, notified_at__isnull=True).update(
                    notified_at=now, status=TimerStatus.FINISHED):
                continue
            what = timer.get_purpose_display().split(' (')[0]
            subject = timer.sample.sample_code if timer.sample_id else (timer.label or timer.instrument.name)
            Notification.objects.create(
                recipient=timer.started_by,
                title=f"{what} time reached: {subject}",
                message=(f"{timer.instrument.asset_tag} {timer.instrument.name}: the {timer.duration_minutes // 60} h "
                         f"{timer.duration_minutes % 60:02d} min {what.lower()} time is over. "
                         f"Take the material out and mark it as unloaded in the LIMS."
                         + (f" ({timer.label})" if timer.label and timer.sample_id else '')),
                event_type=NotificationEventType.TIMER_FINISHED,
                sample=timer.sample,
                instrument=timer.instrument,
            )
            fired += 1
    return fired


def fire_due_timers_safely() -> None:
    """For request handlers: checking timers must never break the page that asked."""
    try:
        fire_due_timers()
    except Exception:
        logger.exception('Equipment timer check failed')

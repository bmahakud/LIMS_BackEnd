"""
Disposal-due alerts for counter-samples in storage (PDF Phase 2: "Mobile — notifications").

R-01 says tested samples are "stored for a predefined period for future reference".
This command finds STORED samples whose retention period has ended (or ends within the
notice window) and notifies the Storage Custodian and Lab Manager — in-app and by mobile push.

Run it once a day (cron / Task Scheduler):
    python manage.py notify_disposal_due
    python manage.py notify_disposal_due --dry-run      # only list, send nothing

Settings (optional, in settings or .env-backed settings):
    LIMS_SAMPLE_RETENTION_DAYS  default 180
    LIMS_DISPOSAL_NOTICE_DAYS   default 7   (warn this many days before the end)

Each sample is alerted only once, so running it daily never creates duplicates.
Nothing is deleted or changed on the sample itself.
"""
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import RoleType
from audit.models import AuditEvent
from communications.models import Notification, NotificationEventType
from communications.services import NotificationService
from samples.models import Sample, SampleStatus

DEFAULT_RETENTION_DAYS = 180
DEFAULT_NOTICE_DAYS = 7
NOTIFY_ROLES = (RoleType.STORAGE_CUSTODIAN, RoleType.LAB_MANAGER)


def stored_since(sample):
    """When the sample entered storage: the audit log of the STORED transition, else last update."""
    event = (
        AuditEvent.objects.filter(
            entity_type='Sample',
            entity_id=str(sample.id),
            changes_json__to_status=SampleStatus.STORED,
        )
        .order_by('-timestamp')
        .first()
    )
    return event.timestamp if event else sample.updated_at


class Command(BaseCommand):
    help = "Notify storage custodians and lab managers about stored samples due for disposal."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List due samples without sending alerts.')

    def handle(self, *args, **options):
        retention_days = int(getattr(settings, 'LIMS_SAMPLE_RETENTION_DAYS', DEFAULT_RETENTION_DAYS))
        notice_days = int(getattr(settings, 'LIMS_DISPOSAL_NOTICE_DAYS', DEFAULT_NOTICE_DAYS))
        dry_run = options['dry_run']
        now = timezone.now()

        already_alerted = set(
            Notification.objects.filter(event_type=NotificationEventType.DISPOSAL_DUE, sample__isnull=False)
            .values_list('sample_id', flat=True)
        )

        due_count = sent = 0
        stored = Sample.objects.filter(status=SampleStatus.STORED).select_related('current_facility')
        for sample in stored:
            due_on = stored_since(sample) + timedelta(days=retention_days)
            if now < due_on - timedelta(days=notice_days):
                continue
            due_count += 1
            due_text = due_on.date().isoformat()
            overdue = now >= due_on
            state = 'OVERDUE' if overdue else 'due'
            if sample.id in already_alerted:
                self.stdout.write(f"  {sample.sample_code}: disposal {state} {due_text} (already alerted)")
                continue
            self.stdout.write(f"  {sample.sample_code}: disposal {state} {due_text}")
            if dry_run:
                continue
            for role in NOTIFY_ROLES:
                created = NotificationService.notify_role(
                    role_type=role,
                    title=f"Disposal {'Overdue' if overdue else 'Due'}: {sample.sample_code}",
                    message=(
                        f"Counter-sample {sample.sample_code} has been in storage for its {retention_days}-day "
                        f"retention period (disposal {'was ' if overdue else ''}due {due_text}). "
                        f"Review and dispose or extend retention."
                    ),
                    event_type=NotificationEventType.DISPOSAL_DUE,
                    facility_id=sample.current_facility_id,
                    sample=sample,
                )
                sent += len(created)

        mode = ' (dry run, nothing sent)' if dry_run else ''
        self.stdout.write(self.style.SUCCESS(
            f"Disposal check{mode}: {due_count} sample(s) due/overdue, {sent} notification(s) created. "
            f"Retention {retention_days} days, notice {notice_days} days."
        ))

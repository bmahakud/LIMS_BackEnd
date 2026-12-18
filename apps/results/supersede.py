"""
Result corrections (re-entry) with audit trail.

When a value is recorded again for the same specimen and parameter (e.g. the lab re-runs
XRF on SP01 because the wrong export was loaded), the new value becomes the one in force:

- the earlier value(s) are marked is_latest=False, so QA, certificates and lab reports
  (which all read is_latest=True results) use only the new value;
- the new result gets the next revision number;
- a ResultRevision row keeps the previous value, who replaced it and when (ISO/IEC 17025
  requires amended results to keep the original value traceable).

Nothing is deleted. Errors here are logged and never block saving a result.
"""
import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


@receiver(post_save, sender='results.Result', dispatch_uid='results_supersede_previous_values')
def supersede_previous_values(sender, instance, created, **kwargs):
    if not created or not instance.is_latest:
        return
    try:
        from .models import Result, ResultRevision

        specimen_id = instance.test_run.assignment.specimen_id
        previous = list(
            Result.objects.filter(
                test_run__assignment__specimen_id=specimen_id,
                parameter_code__iexact=instance.parameter_code,
                is_latest=True,
            ).exclude(pk=instance.pk).order_by('recorded_at')
        )
        if not previous:
            return
        latest_old = previous[-1]
        new_revision = max(r.revision_number for r in previous) + 1
        Result.objects.filter(pk__in=[r.pk for r in previous]).update(is_latest=False)
        Result.objects.filter(pk=instance.pk).update(revision_number=new_revision)
        instance.revision_number = new_revision
        ResultRevision.objects.create(
            result=instance,
            revision_number=new_revision,
            previous_raw_text=latest_old.raw_input_text,
            previous_numeric_value=latest_old.numeric_value,
            reason_for_change=(
                f'Re-entered on Run #{instance.test_run.run_number}; replaces value recorded on '
                f'Run #{latest_old.test_run.run_number} at {latest_old.recorded_at:%Y-%m-%d %H:%M}.'
            ),
            changed_by=instance.technician,
        )
    except Exception:  # pragma: no cover - never block saving a result
        logger.exception('Could not supersede earlier values for result %s', instance.pk)

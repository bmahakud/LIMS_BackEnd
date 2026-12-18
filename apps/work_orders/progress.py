"""
Work order progress tracking.

Before this, nothing marked a test assignment or work order as done: work orders stayed
"Draft / Scheduled" and lab queues never emptied. Now:

- A test run is started   -> its assignment becomes RUNNING, the work order IN_PROGRESS.
- A result is recorded    -> its assignment becomes COMPLETED. Any other assignment for the
  same specimen in the same work order whose test the result also covers (e.g. the AP
  assignment, when one AP & BD calculation records both AP and BD) is completed too.
- All assignments done    -> the work order becomes COMPLETED.

The sample's status follows too:
- First run started       -> PREPARATION becomes TESTING (a new run on a sample already in
  QA_REVIEW sends it back to TESTING).
- No open job left        -> TESTING becomes QA_REVIEW, which notifies the approvers
  ("Sample awaiting QA review").

Works for every way of recording results (calculator, direct entry, instrument feeds),
because it reacts to the records being saved. Errors here never block saving a result.
"""
import logging

from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from .models import AssignmentStatus, TestAssignment, WorkOrderStatus

logger = logging.getLogger(__name__)

OPEN_ASSIGNMENT_STATUSES = (AssignmentStatus.QUEUED, AssignmentStatus.RUNNING)


def _refresh_work_order(work_order):
    if work_order.status == WorkOrderStatus.CANCELLED:
        return
    statuses = list(work_order.assignments.values_list('status', flat=True))
    if not statuses:
        return
    if all(s not in OPEN_ASSIGNMENT_STATUSES for s in statuses):
        new_status = WorkOrderStatus.COMPLETED
    elif any(s != AssignmentStatus.QUEUED for s in statuses):
        new_status = WorkOrderStatus.IN_PROGRESS
    else:
        return
    if work_order.status != new_status:
        work_order.status = new_status
        work_order.save(update_fields=['status', 'updated_at'] if hasattr(work_order, 'updated_at') else ['status'])


def _advance_sample(sample, actor=None, run_started=False):
    """Move the sample along TESTING / QA_REVIEW. Uses the normal transition service, so the
    audit trail and notifications are the same as for a manual status change."""
    from samples.models import SampleStatus
    from samples.services import SampleLifecycleService as SampleService

    if run_started:
        if sample.status in (SampleStatus.PREPARATION, SampleStatus.QA_REVIEW):
            first_time = sample.status == SampleStatus.PREPARATION
            SampleService.advance_status(sample, SampleStatus.TESTING, actor=actor)
            if first_time:
                from projects.vendor_notify import notify_vendor
                notify_vendor(sample=sample, title=f"Testing started: {sample.sample_code}",
                              message="Your sample is now being tested in the Danieli Corus laboratory.")
        return
    if sample.status != SampleStatus.TESTING:
        return
    jobs = TestAssignment.objects.filter(specimen__parent_sample=sample)
    if jobs.exists() and not jobs.filter(status__in=OPEN_ASSIGNMENT_STATUSES).exists():
        SampleService.advance_status(sample, SampleStatus.QA_REVIEW, actor=actor)


def _advance_sample_safely(assignment, actor=None, run_started=False):
    try:
        _advance_sample(assignment.specimen.parent_sample, actor=actor, run_started=run_started)
    except Exception:  # never block a run or a result
        logger.exception('Could not advance sample status for assignment %s', assignment.pk)


def mark_run_started(assignment, actor=None):
    if assignment.status == AssignmentStatus.QUEUED:
        assignment.status = AssignmentStatus.RUNNING
        assignment.started_at = assignment.started_at or timezone.now()
        assignment.save(update_fields=['status', 'started_at'])
    _refresh_work_order(assignment.work_order)
    _advance_sample_safely(assignment, actor=actor, run_started=True)


def mark_results_recorded(assignment, parameter_code=None, actor=None):
    now = timezone.now()
    targets = [assignment]
    if parameter_code:
        targets += list(
            TestAssignment.objects.filter(
                work_order_id=assignment.work_order_id,
                specimen_id=assignment.specimen_id,
                test_method__test_definition__code=parameter_code,
            ).exclude(id=assignment.id)
        )
    for a in targets:
        if a.status in OPEN_ASSIGNMENT_STATUSES:
            a.status = AssignmentStatus.COMPLETED
            a.started_at = a.started_at or now
            a.completed_at = now
            a.save(update_fields=['status', 'started_at', 'completed_at'])
    _refresh_work_order(assignment.work_order)
    _advance_sample_safely(assignment, actor=actor)


@receiver(post_save, sender='results.TestRun', dispatch_uid='work_orders_progress_run_started')
def _on_test_run_saved(sender, instance, created, **kwargs):
    if not created:
        return
    try:
        mark_run_started(instance.assignment, actor=getattr(instance, 'technician', None))
    except Exception:  # never block starting a run
        logger.exception('Could not update work order progress for test run %s', instance.pk)


@receiver(post_save, sender='results.Result', dispatch_uid='work_orders_progress_result_saved')
def _on_result_saved(sender, instance, created, **kwargs):
    if not created:
        return
    try:
        run = instance.test_run
        mark_results_recorded(
            run.assignment, getattr(instance, 'parameter_code', None), actor=getattr(instance, 'technician', None)
        )
    except Exception:  # never block recording a result
        logger.exception('Could not update work order progress for result %s', instance.pk)

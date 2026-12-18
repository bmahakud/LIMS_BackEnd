from datetime import date, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Role, RoleType, OrganizationMembership, User
from audit.models import AuditEvent, AuditAction
from communications.models import Notification, NotificationEventType
from samples.models import Sample, SampleStatus
from tests.test_phase2_comprehensive import phase2_test_env  # noqa: F401  (fixture)


def _stored_sample(env, code, days_in_storage):
    sample = Sample.objects.create(
        sample_code=code, material_lot=env['lot'], current_facility=env['facility'],
        quantity_bricks=2, sampling_date=date(2026, 1, 5), sampled_by='DC Site Inspector',
        status=SampleStatus.STORED,
    )
    event = AuditEvent.objects.create(
        actor=env['manager'], action=AuditAction.UPDATE, entity_type='Sample', entity_id=str(sample.id),
        summary='stored', changes_json={'from_status': 'REPORT_ISSUED', 'to_status': 'STORED'},
    )
    AuditEvent.objects.filter(pk=event.pk).update(timestamp=timezone.now() - timedelta(days=days_in_storage))
    return sample


@pytest.fixture
def disposal_env(phase2_test_env, settings):
    settings.LIMS_SAMPLE_RETENTION_DAYS = 180
    settings.LIMS_DISPOSAL_NOTICE_DAYS = 7
    env = phase2_test_env
    custodian = User.objects.create_user(email='custodian.phase2@dcrs.in', password='StrongPassword123!')
    OrganizationMembership.objects.create(
        user=custodian, organization=env['org'], facility=env['facility'],
        role=Role.objects.get(role_type=RoleType.STORAGE_CUSTODIAN), is_primary=True,
    )
    env['custodian'] = custodian
    env['overdue'] = _stored_sample(env, 'SMP-DISP-OVERDUE', 200)
    env['due_soon'] = _stored_sample(env, 'SMP-DISP-SOON', 175)
    env['fresh'] = _stored_sample(env, 'SMP-DISP-FRESH', 10)
    return env


def _disposal_notifs(**filters):
    return Notification.objects.filter(event_type=NotificationEventType.DISPOSAL_DUE, **filters)


@pytest.mark.django_db
def test_disposal_due_alerts_custodian_and_manager(disposal_env):
    env = disposal_env
    call_command('notify_disposal_due', stdout=StringIO())

    for user in (env['custodian'], env['manager']):
        codes = set(_disposal_notifs(recipient=user).values_list('sample__sample_code', flat=True))
        assert codes == {'SMP-DISP-OVERDUE', 'SMP-DISP-SOON'}
    # Not due yet, and not sent to unrelated roles
    assert not _disposal_notifs(sample=env['fresh']).exists()
    assert not _disposal_notifs(recipient=env['tech']).exists()
    assert _disposal_notifs(sample=env['overdue']).first().title.startswith('Disposal Overdue')


@pytest.mark.django_db
def test_disposal_due_runs_daily_without_duplicates(disposal_env):
    call_command('notify_disposal_due', stdout=StringIO())
    first = _disposal_notifs().count()
    call_command('notify_disposal_due', stdout=StringIO())
    assert _disposal_notifs().count() == first == 4  # 2 samples x (custodian + manager)


@pytest.mark.django_db
def test_disposal_due_dry_run_sends_nothing(disposal_env):
    out = StringIO()
    call_command('notify_disposal_due', '--dry-run', stdout=out)
    assert not _disposal_notifs().exists()
    assert 'SMP-DISP-OVERDUE' in out.getvalue() and 'dry run' in out.getvalue()


@pytest.mark.django_db
def test_disposal_due_alert_visible_in_mobile_alerts(disposal_env):
    env = disposal_env
    call_command('notify_disposal_due', stdout=StringIO())

    c = APIClient(enforce_csrf_checks=True)
    csrf = c.get('/api/v1/auth/csrf/').data['csrfToken']
    login = c.post('/api/v1/auth/login/', {'email': env['custodian'].email, 'password': 'StrongPassword123!'},
                   format='json', HTTP_X_CSRFTOKEN=csrf, HTTP_X_LIMS_CLIENT='mobile')
    phone = APIClient()
    phone.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['mobile_access_token']}")
    res = phone.get('/api/v1/communications/notifications/')
    items = res.data if isinstance(res.data, list) else res.data['results']
    assert {n['event_type'] for n in items} == {NotificationEventType.DISPOSAL_DUE}
    assert len(items) == 2

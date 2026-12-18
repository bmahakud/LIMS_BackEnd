import pytest
from rest_framework.test import APIClient

from accounts.models import OrganizationMembership, Role, RoleType, User
from communications.models import Notification, NotificationEventType
from communications.services import NotificationService
from tests.test_phase2_comprehensive import phase2_test_env  # noqa: F401  (fixture)


@pytest.fixture
def admin_env(phase2_test_env):
    env = phase2_test_env
    admin = User.objects.create_user(email='admin.phase2@dcrs.in', password='StrongPassword123!')
    OrganizationMembership.objects.create(
        user=admin, organization=env['org'], facility=env['facility'],
        role=Role.objects.get(role_type=RoleType.SUPER_ADMIN), is_primary=True,
    )
    env['admin'] = admin
    return env


@pytest.mark.django_db
def test_alert_goes_to_role_holders_when_they_exist(admin_env):
    env = admin_env
    created = NotificationService.notify_role(
        role_type=RoleType.QA_REVIEWER, title='t', message='m',
        event_type=NotificationEventType.TEST_COMPLETED, facility_id=env['facility'].id,
    )
    assert {n.recipient for n in created} == {env['qa']}  # admin not spammed when the role is staffed


@pytest.mark.django_db
def test_alert_falls_back_to_super_admin_when_role_unstaffed(admin_env):
    env = admin_env
    created = NotificationService.notify_role(
        role_type=RoleType.STORAGE_CUSTODIAN, title='Disposal Due: X', message='m',
        event_type=NotificationEventType.DISPOSAL_DUE, facility_id=env['facility'].id,
    )
    assert [n.recipient for n in created] == [env['admin']]


@pytest.mark.django_db
def test_web_bell_unread_count_and_mark_all_read(admin_env):
    env = admin_env
    for i in range(3):
        Notification.objects.create(recipient=env['admin'], title=f'n{i}', message='m',
                                    event_type=NotificationEventType.PENDING_APPROVAL)
    client = APIClient()
    client.force_authenticate(user=env['admin'])
    res = client.get('/api/v1/communications/notifications/unread-count/')
    assert res.status_code == 200 and res.json()['unread_count'] == 3
    res = client.post('/api/v1/communications/notifications/mark-all-read/')
    assert res.status_code == 200 and res.json()['count'] == 3
    assert client.get('/api/v1/communications/notifications/unread-count/').json()['unread_count'] == 0

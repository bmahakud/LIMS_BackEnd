"""Phone pop-ups: message sent to Expo, and sign-out stops alerts on a shared phone."""
import pytest
from rest_framework.test import APIClient

from accounts.models import User
from communications.models import DevicePushToken, Notification, NotificationEventType
from communications.services import PushNotificationService

URL = '/api/v1/communications/push-tokens/'


def _user(email):
    return User.objects.create_user(email=email, password='Password123!', first_name='A', last_name='B')


@pytest.mark.django_db
def test_push_is_sent_to_signed_in_phone_and_stops_after_sign_out(monkeypatch):
    sent = []
    monkeypatch.setattr(PushNotificationService, '_post_to_expo', staticmethod(lambda m: sent.extend(m)))

    class Now:  # run the sender directly instead of in a thread
        def __init__(self, target, args, daemon=None):
            self.run = lambda: target(*args)

        def start(self):
            self.run()
    monkeypatch.setattr('communications.services.threading.Thread', Now)

    a, b = _user('a@dc.com'), _user('b@dc.com')
    token = 'ExponentPushToken[phone1]'
    ca, cb = APIClient(), APIClient()
    ca.force_authenticate(a)
    cb.force_authenticate(b)
    assert ca.post(URL, {'token': token}, format='json').status_code == 201

    def alert(user):
        PushNotificationService.send_for_notification(Notification.objects.create(
            recipient=user, title='Test complete', message='m', event_type=NotificationEventType.TEST_COMPLETED))

    alert(a)
    assert len(sent) == 1
    assert sent[0]['to'] == token and sent[0]['channelId'] == 'default' and sent[0]['priority'] == 'high'

    # Another user cannot switch off A's phone; A's own sign-out does
    assert cb.post(f'{URL}unregister/', {'token': token}, format='json').data['unregistered'] == 0
    assert ca.post(f'{URL}unregister/', {'token': token}, format='json').data['unregistered'] == 1
    alert(a)
    assert len(sent) == 1

    # Next person signs in on the same phone: only their alerts arrive
    assert cb.post(URL, {'token': token}, format='json').status_code == 201
    alert(a)
    alert(b)
    assert len(sent) == 2
    assert DevicePushToken.objects.get(token=token).user == b

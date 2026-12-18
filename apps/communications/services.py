import json
import logging
import threading
import urllib.request
from typing import List

from django.db import transaction
from .models import DevicePushToken, Notification

logger = logging.getLogger(__name__)
EXPO_PUSH_URL = 'https://exp.host/--/api/v2/push/send'


class PushNotificationService:
    """
    Non-blocking Expo Push Notification dispatcher for mobile clients.
    Sends push alerts asynchronously and deactivates invalid/unregistered tokens.
    """

    @staticmethod
    def _post_to_expo(messages: List[dict]) -> None:
        if not messages:
            return
        payload = json.dumps(messages).encode('utf-8')
        req = urllib.request.Request(
            EXPO_PUSH_URL,
            data=payload,
            headers={
                'Accept': 'application/json',
                'Content-Type': 'application/json',
            },
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                body = json.loads(resp.read().decode('utf-8'))
                tickets = body.get('data') or []
                for msg, ticket in zip(messages, tickets):
                    if (
                        isinstance(ticket, dict)
                        and ticket.get('status') == 'error'
                        and ticket.get('details', {}).get('error') == 'DeviceNotRegistered'
                    ):
                        DevicePushToken.objects.filter(token=msg['to']).update(is_active=False)
                    elif isinstance(ticket, dict) and ticket.get('status') == 'error':
                        logger.error("Expo refused a push: %s", ticket.get('message'))
        except Exception as exc:
            logger.warning("Expo push delivery skipped/failed: %s", exc)

    @classmethod
    def send_for_notification(cls, notification: Notification) -> None:
        tokens = list(
            DevicePushToken.objects.filter(
                user_id=notification.recipient_id,
                is_active=True,
            ).values_list('token', flat=True)
        )
        valid_tokens = [
            t for t in tokens
            if t.startswith('ExponentPushToken[') or t.startswith('ExpoPushToken[')
        ]
        if not valid_tokens:
            return

        messages = [
            {
                'to': token,
                'sound': 'default',
                'priority': 'high',
                'channelId': 'default',
                'title': notification.title,
                'body': notification.message,
                'data': {
                    'notification_id': str(notification.id),
                    'event_type': notification.event_type,
                    'sample_id': str(notification.sample_id) if notification.sample_id else None,
                    'work_order_id': str(notification.work_order_id) if notification.work_order_id else None,
                },
            }
            for token in valid_tokens
        ]
        worker = threading.Thread(target=cls._post_to_expo, args=(messages,), daemon=True)
        worker.start()


class NotificationService:
    """
    Creates in-app notifications for every active user holding a given role.

    Used by the sample, results and retest workflows (pending approval, test
    completed, damaged intake, retest spawned). Each created Notification also
    triggers a mobile push through the post_save signal -> PushNotificationService.
    """

    @staticmethod
    def notify_role(
        role_type,
        title: str,
        message: str,
        event_type: str,
        facility_id=None,
        sample=None,
        work_order=None,
        instrument=None,
    ) -> List[Notification]:
        from django.db.models import Q
        from accounts.models import User

        memberships = Q(
            memberships__role__role_type=role_type,
            memberships__is_active=True,
        )
        if facility_id:
            # Staff assigned to this facility, plus organisation-wide staff (no facility).
            memberships &= Q(memberships__facility_id=facility_id) | Q(memberships__facility__isnull=True)

        recipients = User.objects.filter(memberships, is_active=True).distinct()
        if not recipients.exists():
            # Nobody holds this role yet: the Super Admin (full control) receives the alert instead.
            recipients = User.objects.filter(
                memberships__role__role_type='SUPER_ADMIN',
                memberships__is_active=True,
                is_active=True,
            ).distinct()

        # Own savepoint: a notification failure must never break the lab
        # transaction (sample/result save) that called it.
        try:
            with transaction.atomic():
                return [
                    Notification.objects.create(
                        recipient=user,
                        title=title[:200],
                        message=message,
                        event_type=event_type,
                        sample=sample,
                        work_order=work_order,
                        instrument=instrument,
                    )
                    for user in recipients
                ]
        except Exception as exc:
            logger.warning("Notification creation failed for %s: %s", event_type, exc)
            return []

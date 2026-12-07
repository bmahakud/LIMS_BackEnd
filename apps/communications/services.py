import json
import logging
import threading
import urllib.request
from typing import List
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

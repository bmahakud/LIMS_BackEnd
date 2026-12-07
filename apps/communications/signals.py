from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from .models import Notification
from .services import PushNotificationService


@receiver(post_save, sender=Notification)
def dispatch_mobile_push_on_notification(sender, instance: Notification, created: bool, **kwargs):
    if not created:
        return
    transaction.on_commit(lambda: PushNotificationService.send_for_notification(instance))

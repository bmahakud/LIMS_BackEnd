"""
Sends one test alert to a staff user, to check phone pop-ups.

    python manage.py send_test_alert admin@gmail.com
"""
import time

from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from communications.models import DevicePushToken, Notification, NotificationEventType


class Command(BaseCommand):
    help = "Send a test alert to one staff user (Alerts tab and phone pop-up)."

    def add_arguments(self, parser):
        parser.add_argument('email')

    def handle(self, *args, **options):
        user = User.objects.filter(email__iexact=options['email'], is_active=True).first()
        if user is None:
            raise CommandError('No active user with this email.')
        Notification.objects.create(
            recipient=user, title='LIMS test alert', event_type=NotificationEventType.TEST_COMPLETED,
            message='This is a test. If you can see this pop-up, phone alerts are working.')
        phones = DevicePushToken.objects.filter(user=user, is_active=True).count()
        self.stdout.write(f'Alert created. Phones registered for push: {phones}.')
        if phones:
            time.sleep(9)  # the push is sent in the background; let it finish before this command exits
        else:
            self.stdout.write('It pops up within 20 seconds if the app is open.')

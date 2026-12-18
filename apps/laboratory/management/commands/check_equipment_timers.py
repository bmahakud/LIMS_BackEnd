"""Sends the alerts for drying / firing / mixing times that have been reached. Safe to run every minute."""
from django.core.management.base import BaseCommand

from laboratory.timers import fire_due_timers


class Command(BaseCommand):
    help = 'Alert staff whose drying, firing or mixing time has been reached.'

    def handle(self, *args, **options):
        self.stdout.write(f'Timer alerts sent: {fire_due_timers()}')

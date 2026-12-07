from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Seeds Danieli Corus Refractory Lab master data (delegates to seed_industrial_master_data)."

    def handle(self, *args, **options):
        call_command('seed_industrial_master_data')

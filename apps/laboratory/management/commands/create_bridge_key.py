"""
Create (or list / switch off) Instrument Bridge keys.

    python manage.py create_bridge_key --instrument EQ-XRF-01 --name "XRF lab PC"
    python manage.py create_bridge_key --list
    python manage.py create_bridge_key --revoke <key-prefix>

The key is printed once. Put it in the bridge's config.json on that lab PC. Only its hash is
stored, so a lost key cannot be shown again: create a new one and revoke the old one.
"""
import secrets

from django.core.management.base import BaseCommand, CommandError

from laboratory.models import Instrument, InstrumentBridgeKey
from results.bridge_views import hash_key


class Command(BaseCommand):
    help = 'Create, list or revoke Instrument Bridge keys (one key per instrument / lab PC).'

    def add_arguments(self, parser):
        parser.add_argument('--instrument', help='Instrument asset tag, e.g. EQ-XRF-01')
        parser.add_argument('--name', default='', help="Where the key is used, e.g. 'XRF lab PC'")
        parser.add_argument('--list', action='store_true', help='List existing keys')
        parser.add_argument('--revoke', metavar='PREFIX', help='Switch off the key that starts with PREFIX')

    def handle(self, *args, **opts):
        if opts['list']:
            for k in InstrumentBridgeKey.objects.select_related('instrument').order_by('created_at'):
                self.stdout.write(f"{k.key_prefix}…  {k.instrument.asset_tag:<16} {k.name:<24} "
                                  f"{'active' if k.is_active else 'REVOKED'}  last used: {k.last_used_at or '-'}")
            return
        if opts['revoke']:
            n = InstrumentBridgeKey.objects.filter(key_prefix=opts['revoke']).update(is_active=False)
            if not n:
                raise CommandError(f"No key starts with {opts['revoke']!r}.")
            self.stdout.write(self.style.SUCCESS(f'Revoked {n} key(s).'))
            return
        if not opts['instrument']:
            tags = ', '.join(Instrument.objects.order_by('asset_tag').values_list('asset_tag', flat=True))
            raise CommandError(f'Give --instrument. Known instruments: {tags}')
        try:
            inst = Instrument.objects.get(asset_tag__iexact=opts['instrument'])
        except Instrument.DoesNotExist:
            raise CommandError(f"No instrument with asset tag {opts['instrument']!r}.")

        raw = 'lims_bk_' + secrets.token_urlsafe(32)
        InstrumentBridgeKey.objects.create(
            instrument=inst, name=opts['name'] or f'{inst.asset_tag} bridge',
            key_prefix=raw[:16], key_hash=hash_key(raw),
        )
        self.stdout.write(self.style.SUCCESS(f'Bridge key for {inst.asset_tag} ({inst.name}):'))
        self.stdout.write(raw)
        self.stdout.write('Copy it into the bridge config now; it will not be shown again.')

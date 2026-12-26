from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.devices.models import Device
from apps.server.models import ServerConfig
from wireguard.key_manager import decrypt, encrypt, needs_reencryption

FIELDS = {
    ServerConfig: ['private_key', 'ssh_key_encrypted'],
    Device:       ['private_key_encrypted', 'preshared_key_encrypted'],
}


class Command(BaseCommand):
    help = 'Encrypt all stored keys with ENCRYPTION_KEY. Safe to run more than once.'

    def handle(self, *args, **options):
        if not settings.ENCRYPTION_KEY:
            raise CommandError('Set ENCRYPTION_KEY first.')
        count = 0
        with transaction.atomic():
            for model, fields in FIELDS.items():
                for obj in model.objects.all():
                    changed = [f for f in fields if needs_reencryption(getattr(obj, f))]
                    for name in changed:
                        setattr(obj, name, encrypt(decrypt(getattr(obj, name))))
                    if changed:
                        obj.save(update_fields=changed)
                        count += len(changed)
        self.stdout.write(self.style.SUCCESS(f'{count} keys re-encrypted.'))

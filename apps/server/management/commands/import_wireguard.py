from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.server.models import ServerConfig
from apps.server.services import import_peers
from wireguard.parser import parse_config


class Command(BaseCommand):
    help = 'Import existing WireGuard peers from a config file'

    def add_arguments(self, parser):
        parser.add_argument('--config', default='/etc/wireguard/wg0.conf', help='Path to the config file')
        parser.add_argument('--server', type=int, help='Server ID. Only needed with more than one server')
        parser.add_argument('--dry-run', action='store_true', help='Show the peers without saving anything')

    def handle(self, *args, **options):
        path = Path(options['config'])
        if not path.is_file():
            raise CommandError(f'File not found: {path}')
        peers = parse_config(path.read_text()).peers

        servers = ServerConfig.objects.all()
        if options['server']:
            servers = servers.filter(pk=options['server'])
        if servers.count() != 1:
            raise CommandError('Add the server in the dashboard first, or choose one with --server ID.')
        server = servers.get()

        if options['dry_run']:
            for peer in peers:
                self.stdout.write(f'{peer.split_address(server.network)[0] or "no address":<16} {peer.public_key}')
            self.stdout.write(f'{len(peers)} peers found. Nothing was saved.')
            return

        result = import_peers(server, peers)
        for peer, reason in result['skipped']:
            self.stdout.write(self.style.WARNING(f'Skipped {peer.public_key[:12]}: {reason}'))
        self.stdout.write(self.style.SUCCESS(f'{len(result["imported"])} devices imported to {server.name}.'))

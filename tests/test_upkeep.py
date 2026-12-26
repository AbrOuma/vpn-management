from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from apps.devices.models import Device, DeviceUsage
from apps.devices.services import create_device
from apps.devices.usage import _top_of_axis, usage_chart
from apps.server.models import ServerBackup, ServerConfig, ServerHealthStatus
from apps.server.services import refresh_server
from wireguard.key_manager import decrypt, derive_public_key, encrypt, generate_private_key
from wireguard.manager import WireGuardManager

from .base import AppTest
from .fake_server import PRIVATE_KEY
from .test_engine import add_peer


class Usage(AppTest):
    def move(self, received, sent):
        peer = self.fake.live[self.device.public_key]
        peer.last_handshake = int(timezone.now().timestamp())
        peer.bytes_received, peer.bytes_sent = received, sent
        refresh_server(self.server)
        return DeviceUsage.objects.filter(device=self.device).values_list('received', 'sent').first()

    def test_only_new_data_is_counted(self):
        refresh_server(self.server)
        self.assertEqual(self.move(100, 1000), (100, 1000))
        self.assertEqual(self.move(100, 1000), (100, 1000))
        self.assertEqual(self.move(150, 1500), (150, 1500))
        # WireGuard restarted and counts from zero
        self.assertEqual(self.move(20, 30), (170, 1530))

    def test_old_totals_of_an_imported_device_are_not_todays_data(self):
        Device.objects.update(imported=True, on_server=True)
        self.assertIsNone(self.move(5_000_000, 9_000_000))
        self.assertEqual(self.move(5_000_100, 9_000_000), (100, 0))

    def test_older_reading_is_ignored(self):
        refresh_server(self.server)
        self.move(100, 100)
        ServerHealthStatus.objects.update(counters_at=timezone.now() + timedelta(minutes=1))
        self.assertEqual(self.move(50, 50), (100, 100))
        # A clock that jumped far back does not block counting forever
        ServerHealthStatus.objects.update(counters_at=timezone.now() + timedelta(days=1))
        self.assertEqual(self.move(150, 100), (150, 100))

    def test_chart_covers_thirty_days(self):
        today = timezone.localdate()
        for days, amount in ((0, 500), (29, 1000), (30, 9999)):
            DeviceUsage.objects.create(device=self.device, day=today - timedelta(days=days), received=amount, sent=0)
        chart = usage_chart([self.device])
        self.assertEqual((len(chart['days']), chart['received'], chart['top']), (30, 1500, 1024))

    def test_axis_ends_on_a_round_number(self):
        self.assertEqual([_top_of_axis(v) for v in (3, 900, 1500, 5 * 1024 ** 3)], [4, 1000, 2048, 10 * 1024 ** 3])


class Backups(AppTest):
    def restore(self, backup):
        return self.client.post(reverse('server:backup_restore', args=[self.server.pk, backup.pk]), follow=True)

    def test_stored_only_when_the_config_changes(self):
        for _ in range(3):
            refresh_server(self.server)
        count = ServerBackup.objects.count()
        create_device('Phone', 'phone', self.server)
        refresh_server(self.server)
        self.assertEqual(ServerBackup.objects.count(), count + 1)
        newest = ServerBackup.objects.first()
        self.assertEqual((newest.reason, newest.peers), ('app', 2))
        self.assertNotIn(PRIVATE_KEY, newest.content)
        self.assertEqual(decrypt(newest.content).strip(), self.fake.content.strip())

    def test_change_made_on_the_server_is_recorded(self):
        refresh_server(self.server)
        add_peer(self.fake, allowed_ips=['10.0.0.77/32'])
        refresh_server(self.server)
        self.assertEqual(ServerBackup.objects.first().reason, 'outside')

    def test_restore_brings_back_settings_but_never_blocked_or_deleted_devices(self):
        outsider  = add_peer(self.fake, allowed_ips=['10.0.0.77/32'], name='Contractor')
        gone, _   = create_device('Lost phone', 'phone', self.server)
        blocked, _ = create_device('Blocked', 'phone', self.server)
        refresh_server(self.server)
        backup = ServerBackup.objects.first()
        self.client.post(reverse('devices:delete', args=[gone.pk]))
        self.client.post(reverse('devices:disable', args=[blocked.pk]))
        newer, _ = create_device('Newer', 'laptop', self.server)
        WireGuardManager(self.server).apply(remove_unknown=True)
        ServerConfig.objects.update(mtu=1300, listen_port=51999)
        self.server.refresh_from_db()
        WireGuardManager(self.server).apply_interface()

        page = self.client.get(reverse('server:backup', args=[self.server.pk, backup.pk]))
        self.assertNotContains(page, PRIVATE_KEY)
        self.assertEqual([len(page.context['plan'][k]) for k in ('returning', 'left_out')], [1, 1])
        self.restore(backup)
        self.assertEqual(set(self.fake.live), {self.device.public_key, newer.public_key, outsider.public_key})
        self.server.refresh_from_db()
        self.assertEqual((self.server.mtu, self.server.listen_port), (1420, 51820))
        self.assertIn('ListenPort = 51820', self.fake.content)

    def test_restore_with_another_network_is_refused(self):
        refresh_server(self.server)
        backup  = ServerBackup.objects.first()
        content = decrypt(backup.content).replace('10.0.0.1/24', '10.99.0.1/24')
        ServerBackup.objects.filter(pk=backup.pk).update(content=encrypt(content))
        restarts = self.fake.restarts
        self.assertContains(self.restore(backup), 'Nothing was changed')
        self.assertEqual(self.fake.restarts, restarts)

    def test_restoring_an_old_server_key_updates_the_app(self):
        refresh_server(self.server)
        backup, other = ServerBackup.objects.first(), generate_private_key()
        ServerBackup.objects.filter(pk=backup.pk).update(content=encrypt(decrypt(backup.content).replace(PRIVATE_KEY, other)))
        self.restore(backup)
        self.server.refresh_from_db()
        self.assertEqual(self.server.public_key, derive_public_key(other))

    def test_read_only_admin_can_look_but_not_download_or_restore(self):
        refresh_server(self.server)
        backup = ServerBackup.objects.first()
        self.client.force_login(self.read_only)
        self.assertEqual(self.client.get(reverse('server:backup', args=[self.server.pk, backup.pk])).status_code, 200)
        restarts = self.fake.restarts
        self.restore(backup)
        response = self.client.post(reverse('server:backup_download', args=[self.server.pk, backup.pk]))
        self.assertRedirects(response, reverse('accounts:dashboard'))
        self.assertEqual(self.fake.restarts, restarts)


class BackgroundChecks(AppTest):
    def test_overview_warns_when_nothing_runs_them(self):
        url = reverse('accounts:dashboard')
        self.assertContains(self.client.get(url), 'Background checks are not running')
        call_command('monitor', verbosity=0, stdout=StringIO())
        self.assertNotContains(self.client.get(url), 'Background checks are not running')

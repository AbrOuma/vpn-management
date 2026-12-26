from datetime import timedelta
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.devices.models import Device
from apps.devices.services import create_device
from apps.invites.services import generate_client_config
from apps.server.forms import ServerConfigForm, clean_interface_name, clean_vpn_address
from apps.server.models import IPAllocation, ServerConfig, ServerHealthStatus
from apps.server.services import expire_idle_devices, fail_stuck_provisioning, import_peers, refresh_server, refresh_stale_servers
from wireguard.errors import CommandFailed, ConfigProblem
from wireguard.ip_allocator import IPAllocator
from wireguard.key_manager import (
    _legacy_key, decrypt, derive_public_key, encrypt, generate_preshared_key, generate_private_key, needs_reencryption,
)
from wireguard.manager import WireGuardManager
from wireguard.parser import ParsedPeer, parse_config, parse_dump, render_peer

from .base import AppTest


def new_key():
    return derive_public_key(generate_private_key())


def add_peer(fake, **kwargs):
    peer = ParsedPeer(public_key=new_key(), **kwargs)
    fake.content += '\n' + render_peer(peer)
    fake.live[peer.public_key] = peer
    return peer


class Syncing(AppTest):
    def sync(self, **kwargs):
        return WireGuardManager(self.server).apply(**kwargs)

    def test_unknown_peers_survive_until_removed_on_purpose(self):
        peer = add_peer(self.fake, allowed_ips=['10.0.0.77/32'], name='Contractor')
        result = self.sync()
        self.assertIn(peer.public_key, self.fake.live)
        self.assertEqual(result['unknown'][0]['name'], 'Contractor')
        self.sync(remove_unknown=True)
        self.assertNotIn(peer.public_key, self.fake.live)
        self.assertTrue(self.on_server())

    def test_import_keeps_preshared_key_and_lan(self):
        psk  = generate_preshared_key()
        peer = add_peer(self.fake, preshared_key=psk, allowed_ips=['10.0.0.9/32', '192.168.50.0/24'], name='Gateway')
        result = import_peers(self.server, [peer])
        device = result['imported'][0]
        self.assertEqual((device.name, device.ip_address, device.extra_allowed_ips), ('Gateway', '10.0.0.9', '192.168.50.0/24'))
        self.sync()
        self.assertEqual(self.fake.live[peer.public_key].preshared_key, psk)
        self.assertEqual(self.fake.routes, {'192.168.50.0/24'})
        Device.objects.filter(pk=device.pk).update(status=Device.Status.DISABLED)
        self.sync()
        self.assertEqual(self.fake.routes, set())

    def test_devices_from_older_versions_are_repaired_not_broken(self):
        psk  = generate_preshared_key()
        peer = add_peer(self.fake, preshared_key=psk, allowed_ips=['10.0.0.9/32', '192.168.50.0/24'])
        device = import_peers(self.server, [peer])['imported'][0]
        Device.objects.filter(pk=device.pk).update(preshared_key_encrypted='', extra_allowed_ips=None)
        self.sync()
        self.assertEqual(self.fake.live[peer.public_key].preshared_key, psk)
        self.assertIn('192.168.50.0/24', self.fake.live[peer.public_key].allowed_ips)
        device.refresh_from_db()
        self.assertEqual(decrypt(device.preshared_key_encrypted), psk)

    def test_interface_section_is_kept_without_saveconfig(self):
        self.assertIn('Address = 10.0.0.1/24', self.fake.content)
        self.assertNotIn('SaveConfig', self.fake.content)

    def test_failed_write_is_an_error(self):
        self.fake.reject_write = True
        with self.assertRaises(CommandFailed):
            self.sync()
        self.assertEqual(self.server.health.sync_state, 'failed')

    def test_config_without_private_key_is_never_touched(self):
        self.fake.content = '[Interface]\nAddress = 10.0.0.1/24\n'
        before = self.fake.content
        with self.assertRaises(ConfigProblem):
            self.sync()
        self.assertEqual(self.fake.content, before)

    def test_applying_settings_restarts_and_keeps_everyone(self):
        peer = add_peer(self.fake, allowed_ips=['10.0.0.77/32'])
        ServerConfig.objects.filter(pk=self.server.pk).update(mtu=1380)
        self.server.refresh_from_db()
        self.assertTrue(refresh_server(self.server).interface_drift)
        WireGuardManager(self.server).apply_interface()
        self.assertEqual(self.fake.restarts, 1)
        self.assertIn('MTU = 1380', self.fake.content)
        self.assertEqual(set(self.fake.live), {peer.public_key, self.device.public_key})
        self.assertFalse(self.server.health.interface_drift)


class Checking(AppTest):
    def check(self):
        self.server.refresh_from_db()
        return refresh_server(self.server)

    def test_stats_are_stored(self):
        peer = self.fake.live[self.device.public_key]
        peer.last_handshake, peer.bytes_received = int(timezone.now().timestamp()), 123
        health = self.check()
        device = self.reload()
        self.assertEqual((health.state, health.peers_online, device.bytes_received), ('up', 1, 123))
        self.assertTrue(device.is_online)

    def test_switched_off_device_goes_offline_before_the_handshake_expires(self):
        peer = self.fake.live[self.device.public_key]
        peer.last_handshake, peer.bytes_received = int(timezone.now().timestamp()) - 100, 500
        self.check()
        self.assertTrue(self.reload().is_online)
        # One quiet check is not enough, because a device may answer late
        Device.objects.update(last_seen=timezone.now() - timedelta(seconds=15))
        self.check()
        self.assertTrue(self.reload().is_online)
        Device.objects.update(last_seen=timezone.now() - timedelta(seconds=25))
        self.check()
        self.assertFalse(self.reload().is_online)
        peer.bytes_received += 32
        self.check()
        self.assertTrue(self.reload().is_online)

    def test_devices_stay_online_between_checks(self):
        """Only a check can call a device quiet, not time passing without checks."""
        peer = self.fake.live[self.device.public_key]
        peer.last_handshake, peer.bytes_received = int(timezone.now().timestamp()), 500
        self.check()
        old = timezone.now() - timedelta(seconds=90)
        Device.objects.update(last_seen=old, last_handshake=old)
        self.assertTrue(self.reload().is_online)

    def test_old_data_does_not_count_as_just_seen(self):
        peer = self.fake.live[self.device.public_key]
        peer.last_handshake, peer.bytes_received = int(timezone.now().timestamp()) - 9000, 500
        self.check()
        device = self.reload()
        self.assertEqual(device.last_contact, device.last_handshake)

    def test_changed_mtu_is_noticed(self):
        self.assertFalse(self.check().interface_drift)
        ServerConfig.objects.filter(pk=self.server.pk).update(mtu=1380)
        self.assertTrue(self.check().interface_drift)

    def test_differences_are_counted(self):
        Device.objects.filter(pk=self.device.pk).update(status=Device.Status.REVOKED)
        health = self.check()
        self.assertEqual((health.sync_state, health.pending_changes), ('pending', 1))
        self.assertEqual(self.reload().sync_problem, 'Still has access on the server')

    def test_alert_after_two_failures_and_on_recovery_only_once(self):
        self.check()
        self.fake.running = False
        self.assertEqual(self.check().state, 'stopped')
        self.assertEqual(mail.outbox, [])
        self.check()
        self.check()
        self.assertEqual([m.subject for m in mail.outbox], ['[VPN Manager] Server Down: Hub'])
        self.assertEqual(mail.outbox[0].to, ['super@example.com'])
        self.fake.running = True
        self.check()
        self.check()
        self.assertEqual(len(mail.outbox), 2)

    def test_unreachable_server_is_asked_less_often(self):
        self.check()
        for failures, age, expected in [(0, 15, 1), (1, 15, 0), (1, 25, 1), (9, 200, 0), (9, 310, 1)]:
            with self.subTest(failures=failures, age=age):
                ServerHealthStatus.objects.update(
                    failures=failures, checked_at=timezone.now() - timedelta(seconds=age), refresh_started_at=None
                )
                self.assertEqual(refresh_stale_servers(), expected)

    def test_monitor_checks_each_server_once(self):
        output = StringIO()
        call_command('monitor', stdout=output, skip_checks=False)
        self.assertEqual(output.getvalue().count('Hub'), 1)

    def test_pages_do_not_wait_for_an_unreachable_server(self):
        self.fake.reachable = False
        for name, args in [('devices:list', []), ('server:list', []), ('accounts:dashboard', []),
                           ('server:overview', [self.server.pk]), ('devices:detail', [self.device.pk])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200)


class IdleDevices(AppTest):
    def expire(self, **changes):
        refresh_server(self.server)
        Device.objects.filter(pk=self.device.pk).update(**changes)
        return expire_idle_devices()

    def test_new_device_is_left_alone(self):
        self.assertEqual(self.expire(), [])

    def test_recently_enabled_device_is_left_alone(self):
        old = timezone.now() - timedelta(days=90)
        self.assertEqual(self.expire(created_at=old, last_handshake=old), [])

    def test_idle_device_is_disabled_on_the_server_too(self):
        old = timezone.now() - timedelta(days=40)
        self.assertEqual(len(self.expire(created_at=old, status_changed_at=old, last_handshake=old)), 1)
        self.assertFalse(self.on_server())
        self.assertEqual(mail.outbox[-1].to, ['jane@example.com'])

    def test_no_decision_without_a_recent_check(self):
        old = timezone.now() - timedelta(days=40)
        refresh_server(self.server)
        ServerHealthStatus.objects.update(checked_at=timezone.now() - timedelta(hours=3))
        Device.objects.update(created_at=old, status_changed_at=old)
        self.assertEqual(expire_idle_devices(), [])

    @override_settings(IDLE_DEVICE_DAYS=0)
    def test_can_be_turned_off(self):
        old = timezone.now() - timedelta(days=400)
        self.assertEqual(self.expire(created_at=old, status_changed_at=old), [])


class Servers(AppTest):
    def test_remove_needs_the_name(self):
        for name in ('server:delete', 'server:wipe_peers', 'server:destroy_vm'):
            self.client.post(reverse(name, args=[self.server.pk]), {'confirm_name': 'hub'})
        self.assertTrue(ServerConfig.objects.exists())

    def test_cut_off_removes_every_peer_first(self):
        add_peer(self.fake, allowed_ips=['10.0.0.77/32'])
        self.fake.reachable = False
        self.client.post(reverse('server:wipe_peers', args=[self.server.pk]), {'confirm_name': 'Hub'})
        self.assertTrue(ServerConfig.objects.exists())
        self.fake.reachable = True
        self.client.post(reverse('server:wipe_peers', args=[self.server.pk]), {'confirm_name': 'Hub'})
        self.assertEqual(self.fake.live, {})
        self.assertFalse(ServerConfig.objects.exists())

    def test_import_through_the_pages(self):
        add_peer(self.fake, allowed_ips=['10.0.0.9/32'], preshared_key=generate_preshared_key(), name='Tablet')
        page = self.client.get(reverse('server:import', args=[self.server.pk]) + '?from_server=1')
        self.assertEqual(page.context['new_count'], 1)
        self.assertNotIn('PresharedKey', str(dict(self.client.session)))
        self.client.post(reverse('server:import_commit', args=[self.server.pk]))
        self.assertTrue(Device.objects.get(name='Tablet').preshared_key_encrypted)

    def test_setup_log_stays_available(self):
        overview, log = reverse('server:overview', args=[self.server.pk]), reverse('server:provisioning_progress', args=[self.server.pk])
        self.assertNotContains(self.client.get(overview), 'View setup log')
        ServerConfig.objects.update(provisioning_status='provisioned', provisioning_log='VM created.')
        self.assertContains(self.client.get(overview), 'View setup log')
        page = self.client.get(log)
        self.assertContains(page, 'VM created.')
        self.assertContains(page, 'Open server')

    def test_stuck_setup_is_marked_failed(self):
        ServerConfig.objects.update(provisioning_status='provisioning', provisioning_updated_at=timezone.now())
        self.assertEqual(fail_stuck_provisioning(), 0)
        ServerConfig.objects.update(provisioning_updated_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(fail_stuck_provisioning(), 1)

    def test_address_change_must_fit_existing_devices(self):
        form = ServerConfigForm({
            'name': 'Hub', 'ssh_host': '192.0.2.1', 'ssh_port': 22, 'ssh_user': 'u', 'interface_name': 'wg0',
            'listen_port': 51820, 'address': '10.9.0.1/24', 'dns_servers': '1.1.1.1', 'mtu': 1420,
        }, instance=self.server)
        self.assertIn('address', form.errors)

    def test_every_page_opens(self):
        self.client.force_login(self.super_admin)
        pages = [
            ('accounts:dashboard', []), ('accounts:settings', []), ('accounts:activity', []), ('accounts:admin_list', []),
            ('accounts:admin_add', []), ('accounts:admin_edit', [self.net_admin.pk]), ('server:list', []),
            ('server:create_choice', []), ('server:add', []), ('server:provision_existing', []),
            ('server:provision_gcp', []), ('server:provision_aws', []), ('server:overview', [self.server.pk]),
            ('server:setup', [self.server.pk]), ('server:import', [self.server.pk]),
            ('server:provisioning_progress', [self.server.pk]), ('devices:list', []), ('devices:add', []),
            ('devices:detail', [self.device.pk]), ('devices:edit', [self.device.pk]), ('devices:status_poll', []),
            ('devices:traffic', [self.device.pk]), ('users:list', []), ('users:add', []),
            ('users:detail', [self.person.pk]), ('users:edit', [self.person.pk]), ('users:groups', []),
        ]
        for name, args in pages:
            with self.subTest(name):
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200)
        self.assertContains(self.client.post(reverse('devices:config', args=[self.device.pk])), 'PrivateKey')
        self.assertRedirects(self.client.get('/dashboard/'), '/devices/')


class Addresses(AppTest):
    def test_failed_creation_does_not_use_up_an_address(self):
        free = IPAllocation.objects.filter(status='free').count()
        with self.assertRaises(Exception):
            create_device('x' * 500, 'phone', None)
        self.assertEqual(IPAllocation.objects.filter(status='free').count(), free)

    def test_rebuild_repairs_leaked_addresses(self):
        address = self.device.ip_address
        IPAllocation.objects.filter(ip_address='10.0.0.50').update(status='assigned')
        IPAllocator(self.server).rebuild_pool()
        self.assertEqual(IPAllocation.objects.get(ip_address='10.0.0.50').status, 'free')
        self.assertEqual(IPAllocation.objects.count(), 253)
        self.assertEqual(self.reload().ip_address, address)


class Keys(AppTest):
    def test_values_from_older_versions_are_readable_and_upgraded(self):
        import base64
        import os

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = os.urandom(12)
        old   = base64.b64encode(nonce + AESGCM(_legacy_key()).encrypt(nonce, b'secret', None)).decode()
        self.assertEqual(decrypt(old), 'secret')
        ServerConfig.objects.update(private_key=old)
        call_command('reencrypt_keys', stdout=StringIO())
        value = ServerConfig.objects.get().private_key
        self.assertFalse(needs_reencryption(value))
        with override_settings(SECRET_KEY='changed'):
            self.assertEqual(decrypt(value), 'secret')

    def test_lost_key_is_explained(self):
        value = encrypt('secret')
        with override_settings(ENCRYPTION_KEY='other', SECRET_KEY='other'):
            with self.assertRaisesMessage(ConfigProblem, 'could not be decrypted'):
                decrypt(value)


class Parsing(SimpleTestCase):
    def test_config(self):
        config = parse_config(
            '[Interface]\nAddress = 10.0.0.1/24\nPostUp = a = b\n\n# Gate\n[Peer]\nPublicKey = AAA=\n'
            'AllowedIPs = 10.0.0.2/32, 192.168.1.0/24\n\n[Peer]\n# Phone\nPublicKey = BBB=\n'
        )
        self.assertEqual(config.get('postup'), 'a = b')
        self.assertEqual([(p.name, p.public_key) for p in config.peers], [('Gate', 'AAA='), ('Phone', 'BBB=')])
        self.assertEqual(config.peers[0].allowed_ips, ['10.0.0.2/32', '192.168.1.0/24'])

    def test_dump(self):
        interface, peers = parse_dump('PRIV\tPUB\t51820\toff\nK\t(none)\t(none)\t10.0.0.2/32\t0\t1\t2\toff\n')
        self.assertEqual(interface['listen_port'], 51820)
        self.assertEqual((peers['K'].endpoint, peers['K'].last_handshake, peers['K'].keepalive), ('', 0, 0))

    def test_a_name_cannot_add_config_lines(self):
        text = render_peer(ParsedPeer(public_key='K', name='x\n[Peer]\nPublicKey = EVIL'))
        self.assertEqual(len(parse_config(text).peers), 1)

    def test_form_values_that_reach_a_root_shell(self):
        for bad in ('wg0; reboot', '../wg0', 'a' * 16, '$(id)', ''):
            with self.subTest(bad), self.assertRaises(Exception):
                clean_interface_name(bad)
        for bad in ('10.0.0.0/24', '10.0.0.1', '10.0.0.1/8', 'x'):
            with self.subTest(bad), self.assertRaises(Exception):
                clean_vpn_address(bad)


class DeviceNames(AppTest):
    def test_unusual_names_are_safe_everywhere(self):
        name = '<script>alert(1)</script>\'"&'
        device, _ = create_device(name, 'phone', self.server)
        self.assertNotContains(self.client.get(reverse('server:overview', args=[self.server.pk])), '<script>alert')
        self.assertEqual(self.fake.live[device.public_key].name, name)
        response = self.client.post(reverse('devices:config', args=[device.pk]), {'download': '1'})
        self.assertRegex(response.headers['Content-Disposition'], r'filename="[A-Za-z0-9_=+.-]+\.conf"')


class FullTraffic(AppTest):
    def config(self, device=None):
        return generate_client_config(device or self.reload())

    def test_device_follows_the_server_unless_it_has_its_own_setting(self):
        self.assertIn('AllowedIPs = 10.0.0.0/24\n', self.config())
        ServerConfig.objects.update(traffic='all')
        self.assertIn('AllowedIPs = 0.0.0.0/0, ::/0\n', self.config())
        Device.objects.update(traffic='vpn')
        self.assertIn('AllowedIPs = 10.0.0.0/24\n', self.config())

    def test_edit_tells_to_set_up_again_and_leaves_the_server_alone(self):
        writes   = self.fake.writes
        response = self.client.post(reverse('devices:edit', args=[self.device.pk]), {
            'name': self.device.name, 'device_type': self.device.device_type, 'user': self.device.user_id or '',
            'traffic': 'all', 'extra_allowed_ips': '',
        }, follow=True)
        self.assertContains(response, 'Set up the device again')
        self.assertEqual((self.reload().traffic, self.fake.writes), ('all', writes))

    def test_warns_when_the_server_has_no_nat(self):
        ServerConfig.objects.update(post_up='')
        data = {'name': 'Tablet', 'device_type': 'phone', 'server': self.server.pk, 'user': '', 'traffic': 'all'}
        self.assertContains(self.client.post(reverse('devices:add'), data, follow=True), 'has no NAT rule')
        ServerConfig.objects.update(post_up='iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE')
        self.assertNotContains(
            self.client.post(reverse('devices:add'), {**data, 'name': 'Second'}, follow=True), 'has no NAT rule'
        )


class Groups(AppTest):
    def test_old_department_link_still_works(self):
        self.assertRedirects(self.client.get('/users/departments/'), reverse('users:groups'))

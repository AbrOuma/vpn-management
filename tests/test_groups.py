from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import AuditLog
from apps.devices.models import Device
from apps.invites.services import generate_client_config
from apps.server.models import ServerConfig, ServerHealthStatus
from apps.server.services import refresh_server
from apps.users.models import Group, GroupRule, MagicLinkToken, VPNUser
from wireguard import access

from .base import AppTest


class GroupLimits(AppTest):
    def setUp(self):
        super().setUp()
        self.group = Group.objects.create(name='Contractors', limited=True)
        self.rule  = GroupRule.objects.create(group=self.group, destination='192.168.50.10/32', protocol='tcp', ports='102, 502')

    def join(self):
        self.client.post(reverse('users:edit', args=[self.person.pk]), {
            'full_name': 'Jane', 'email': self.person.email, 'group': self.group.pk, 'access_until': '', 'notes': '',
        })

    def script(self):
        return self.fake.rules.script if self.fake.rules else ''

    def save_group(self, rules, limited='True', **extra):
        data = {'name': 'Contractors', 'limited': limited, 'rules-TOTAL_FORMS': len(rules),
                'rules-INITIAL_FORMS': sum('id' in r for r in rules), **extra}
        for i, rule in enumerate(rules):
            for key, value in {'description': '', 'protocol': 'any', 'ports': '', **rule}.items():
                data[f'rules-{i}-{key}'] = value
        return self.client.post(reverse('users:group_edit', args=[self.group.pk]), data, follow=True)

    def test_server_without_limited_devices_gets_no_rules(self):
        refresh_server(self.server)
        self.assertIsNone(self.fake.rules)
        self.assertNotIn('PreUp', self.fake.content)

    def test_joining_and_leaving_a_group_changes_the_server(self):
        self.join()
        ip = self.reload().ip_address
        self.assertIn(f'-A WGM-wg0 -s {ip}/32 -g WGM-wg0-{self.group.pk}', self.script())
        self.assertIn('-d 192.168.50.10/32 -p tcp -m multiport --dports 102,502 -j RETURN', self.script())
        self.assertIn('PreUp = /etc/wireguard/wgm-access-wg0.sh', self.fake.content)
        self.group.users.update(group=None)
        self.client.post(reverse('server:sync', args=[self.server.pk]))
        self.assertIsNone(self.fake.rules)
        self.assertNotIn('PreUp', self.fake.content)

    def test_networks_behind_a_device_are_limited_too(self):
        Device.objects.update(extra_allowed_ips='192.168.77.0/24')
        self.join()
        self.assertIn('-A WGM-wg0 -s 192.168.77.0/24 -g', self.script())

    def test_last_rule_refuses_everything_else(self):
        self.join()
        lines = [line for line in self.script().splitlines() if line.startswith(f'-A WGM-wg0-{self.group.pk} ')]
        self.assertEqual(lines[-1], f'-A WGM-wg0-{self.group.pk} -g WGM-wg0-0')
        self.assertIn('-A WGM-wg0-0 -j REJECT', self.script())

    def test_internet_never_includes_private_networks_or_the_server(self):
        Group.objects.update(internet=True)
        self.join()
        lines = [line for line in self.script().splitlines() if line.startswith(f'-A WGM-wg0-{self.group.pk} ')]
        allowed = next(i for i, line in enumerate(lines) if '! --dst-type LOCAL' in line)
        for network in ('10.0.0.0/8', '192.168.0.0/16', '169.254.0.0/16', '10.0.0.0/24'):
            self.assertLess(next(i for i, line in enumerate(lines) if f'-d {network} -g WGM-wg0-0' in line), allowed)

    def test_form_saves_rules_and_updates_the_server_once(self):
        self.join()
        writes = self.fake.writes
        self.save_group([
            {'id': self.rule.pk, 'destination': '192.168.50.10', 'protocol': 'tcp', 'ports': '502'},
            {'destination': '192.168.60.0/24', 'description': 'Lab'},
        ])
        self.assertEqual(self.fake.writes, writes + 1)
        self.assertIn('--dports 502 ', self.script())
        self.assertIn('-d 192.168.60.0/24 -j RETURN', self.script())

    def test_form_refuses_bad_rules(self):
        for rule, text in [
            ({'destination': 'plc-1'}, 'Enter an address or network'), ({'destination': '0.0.0.0/0'}, 'Tick the internet option'),
            ({'destination': '10.0.0.9', 'protocol': 'tcp', 'ports': '502;reboot'}, 'Write ports like'),
            ({'destination': '10.0.0.9', 'protocol': 'tcp', 'ports': '70000'}, 'not a valid port'),
            ({'destination': '10.0.0.9', 'ports': '502'}, 'Choose TCP or UDP'),
        ]:
            with self.subTest(rule=rule):
                self.assertContains(self.save_group([rule]), text)
        self.assertEqual(self.group.rules.count(), 1)

    def test_many_ports_are_split_over_several_rules(self):
        rule  = GroupRule(destination='10.0.0.9/32', protocol='udp', ports=', '.join(f'{p}-{p + 1}' for p in range(100, 120, 2)))
        lines = access._allow(rule)
        self.assertEqual([line.count(':') for line in lines], [7, 3])

    def test_limited_group_with_users_cannot_be_deleted(self):
        self.join()
        self.assertContains(self.client.post(reverse('users:group_delete', args=[self.group.pk]), follow=True), 'was not deleted')
        self.assertTrue(Group.objects.exists())
        self.group.users.update(group=None)
        self.client.post(reverse('users:group_delete', args=[self.group.pk]))
        self.assertFalse(Group.objects.exists())

    def test_missing_rules_are_put_back(self):
        self.join()
        self.fake.rules = None
        refresh_server(self.server)
        self.assertIsNotNone(self.fake.rules)
        self.assertTrue(AuditLog.objects.filter(action='Group Limits Restored').exists())

    def test_client_config_gets_the_networks_it_may_reach(self):
        ServerConfig.objects.update(routed_networks='192.168.50.0/24')
        self.assertIn('AllowedIPs = 10.0.0.0/24, 192.168.50.0/24\n', generate_client_config(self.reload()))
        self.join()
        self.assertIn('AllowedIPs = 10.0.0.0/24, 192.168.50.10/32\n', generate_client_config(self.reload()))

    def test_read_only_admin_cannot_change_groups(self):
        self.client.force_login(self.read_only)
        self.save_group([], limited='False')
        self.group.refresh_from_db()
        self.assertTrue(self.group.limited)


class EndDates(AppTest):
    yesterday = property(lambda self: timezone.localdate() - timedelta(days=1))

    def test_last_day_still_works_and_the_next_does_not(self):
        Device.objects.update(access_until=timezone.localdate())
        self.assertTrue(self.reload().has_access)
        Device.objects.update(access_until=self.yesterday)
        self.assertEqual((self.reload().has_access, self.device.display_status), (False, 'ended'))

    def test_check_removes_access_that_ran_out(self):
        for change in (
            lambda: Device.objects.update(access_until=self.yesterday),
            lambda: VPNUser.objects.update(access_until=self.yesterday),
        ):
            change()
            refresh_server(self.server)
            self.assertFalse(self.on_server())
            Device.objects.update(access_until=None)
            VPNUser.objects.update(access_until=None)
            self.client.post(reverse('server:sync', args=[self.server.pk]))
            self.assertTrue(self.on_server())
        self.assertEqual(AuditLog.objects.filter(action='Access Ended', target='Laptop').count(), 2)

    def test_later_date_gives_access_back(self):
        Device.objects.update(access_until=self.yesterday)
        refresh_server(self.server)
        self.client.post(reverse('devices:edit', args=[self.device.pk]), {
            'name': 'Laptop', 'device_type': 'laptop', 'user': self.person.pk, 'traffic': '', 'extra_allowed_ips': '',
            'access_until': timezone.localdate() + timedelta(days=5),
        })
        self.assertTrue(self.on_server())

    def test_ended_user_cannot_use_the_portal(self):
        VPNUser.objects.update(access_until=self.yesterday)
        self.client.logout()
        self.client.post(reverse('portal:login'), {'email': self.person.email})
        self.assertFalse(MagicLinkToken.objects.exists())


class Retrying(AppTest):
    def disable_while_offline(self):
        self.fake.reachable = False
        self.client.post(reverse('devices:disable', args=[self.device.pk]))
        self.fake.reachable = True
        self.assertTrue(self.on_server())

    def test_blocking_reaches_the_server_once_it_is_back(self):
        self.disable_while_offline()
        self.assertEqual(self.server.health.sync_state, 'failed')
        refresh_server(self.server)
        self.assertFalse(self.on_server())
        health = self.server.health
        self.assertEqual((health.sync_state, health.sync_error, health.retry_at), ('synced', '', None))
        self.assertTrue(AuditLog.objects.filter(action='Change Completed').exists())

    def test_waits_longer_after_each_failure(self):
        self.fake.reject_write = True
        waits = []
        for _ in range(7):
            self.client.post(reverse('devices:disable', args=[self.device.pk]))
            waits.append(round((self.server.health.retry_at - timezone.now()).total_seconds()))
        self.assertEqual(waits, [15, 30, 60, 120, 240, 300, 300])
        writes = self.fake.writes
        refresh_server(self.server)
        self.assertEqual(self.server.health.sync_state, 'failed')
        self.fake.reject_write = False
        ServerHealthStatus.objects.update(retry_at=timezone.now(), reachable=True)
        refresh_server(self.server)
        self.assertEqual(self.fake.writes, writes + 1)

    def test_differences_nobody_asked_for_are_only_shown(self):
        """A server from before the upgrade must not be changed without a click."""
        Device.objects.update(status='disabled')
        refresh_server(self.server)
        self.assertTrue(self.on_server())
        self.assertEqual(self.server.health.sync_state, 'pending')

    def test_failed_deletion_is_not_retried(self):
        self.fake.reachable = False
        self.client.post(reverse('devices:delete', args=[self.device.pk]))
        self.fake.reachable = True
        self.assertIsNone(self.server.health.retry_at)
        refresh_server(self.server)
        self.assertTrue(self.on_server())


class TrafficWords(AppTest):
    def test_forms_say_what_the_server_default_is(self):
        words = 'Server default: only traffic for the VPN network'
        self.assertContains(self.client.get(reverse('devices:add')), words)
        self.assertContains(self.client.get(reverse('devices:edit', args=[self.device.pk])), words)
        # With servers that differ, nobody can say it before one is chosen
        ServerConfig.objects.create(name='Exit', ssh_host='192.0.2.8', public_ip='192.0.2.8', traffic='all')
        page = self.client.get(reverse('devices:add'))
        self.assertContains(page, '>Server default<')
        self.assertContains(self.client.get(reverse('devices:edit', args=[self.device.pk])), words)

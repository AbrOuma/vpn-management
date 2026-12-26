import re
from unittest.mock import patch

from django.core import mail
from django.test import Client
from django.urls import reverse

from apps.accounts.models import Account
from apps.devices.models import Device
from apps.devices.services import create_device
from apps.invites.models import DeviceInvite
from apps.portal.services import create_magic_link
from apps.server.models import IPAllocation, ServerConfig
from apps.users.models import VPNUser

from .base import AppTest


class ChangingAccess(AppTest):
    def post(self, name, *args, **data):
        return self.client.post(reverse(name, args=args), data)

    def test_disable_and_enable_reach_the_server(self):
        self.post('devices:disable', self.device.pk)
        self.assertFalse(self.on_server())
        self.post('devices:enable', self.device.pk)
        self.assertTrue(self.on_server())

    def test_revoke_is_final_and_cancels_links(self):
        invite = DeviceInvite.objects.create(device=self.device)
        self.post('devices:revoke', self.device.pk)
        self.assertFalse(self.on_server())
        self.post('devices:enable', self.device.pk)
        self.assertEqual(self.reload().status, Device.Status.REVOKED)
        self.assertFalse(self.on_server())
        invite.refresh_from_db()
        self.assertEqual(invite.status, DeviceInvite.Status.REVOKED)

    def test_bulk_actions_reach_the_server(self):
        other, _ = create_device('Phone', 'phone', self.server)
        self.post('devices:bulk_action', action='disable', device_ids=[self.device.pk, other.pk])
        self.assertEqual(self.fake.live, {})
        self.post('devices:bulk_action', action='delete', device_ids=[self.device.pk, other.pk])
        self.assertFalse(Device.objects.exists())

    def test_suspending_a_user_cuts_off_all_their_devices(self):
        self.post('users:suspend', self.person.pk)
        self.assertFalse(self.on_server())
        self.post('users:activate', self.person.pk)
        self.assertTrue(self.on_server())

    def test_deleting_a_user_removes_devices_and_frees_addresses(self):
        address = self.device.allocated_ip_id
        self.post('users:delete', self.person.pk)
        self.assertFalse(self.on_server())
        self.assertFalse(VPNUser.objects.exists())
        self.assertEqual(IPAllocation.objects.get(pk=address).status, IPAllocation.Status.FREE)

    def test_unreachable_server_is_reported_and_can_be_retried(self):
        self.fake.reachable = False
        response = self.client.post(reverse('devices:revoke', args=[self.device.pk]), follow=True)
        self.assertContains(response, 'NOT on the server')
        self.assertTrue(self.on_server())
        self.assertEqual(self.server.health.sync_state, 'failed')
        self.fake.reachable = True
        self.post('devices:revoke', self.device.pk)
        self.assertFalse(self.on_server())

    def test_nothing_is_deleted_while_access_remains(self):
        self.fake.reachable = False
        self.post('devices:delete', self.device.pk)
        self.post('users:delete', self.person.pk)
        self.assertTrue(Device.objects.filter(pk=self.device.pk).exists())
        self.assertTrue(VPNUser.objects.exists())


class ReadOnlyAdmins(AppTest):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.read_only)

    def test_no_change_or_secret_is_available(self):
        server, device, person = self.server.pk, self.device.pk, self.person.pk
        before = self.fake.writes
        urls = [
            reverse('server:download_ssh_key', args=[server]), reverse('server:sync', args=[server]),
            reverse('server:health', args=[server]), reverse('server:apply_interface', args=[server]),
            reverse('server:delete', args=[server]), reverse('server:wipe_peers', args=[server]),
            reverse('server:import_commit', args=[server]), reverse('server:repopulate_pool', args=[server]),
            reverse('server:trust_host_key', args=[server]), reverse('server:setup', args=[server]),
            reverse('devices:config', args=[device]), reverse('devices:send_link', args=[device]),
            reverse('devices:disable', args=[device]), reverse('devices:revoke', args=[device]),
            reverse('devices:delete', args=[device]), reverse('devices:edit', args=[device]),
            reverse('users:suspend', args=[person]), reverse('users:delete', args=[person]),
            reverse('users:edit', args=[person]), reverse('users:add'), reverse('devices:add'), reverse('server:add'),
            reverse('server:create_choice'), reverse('server:import', args=[server]),
        ]
        for url in urls:
            with self.subTest(url):
                response = self.client.post(url, {'confirm_name': 'Hub'})
                self.assertRedirects(response, reverse('accounts:dashboard'), fetch_redirect_response=False)
        self.assertEqual(self.fake.writes, before)
        self.assertTrue(ServerConfig.objects.exists())

    def test_pages_do_not_offer_actions(self):
        for name, args in [('server:overview', [self.server.pk]), ('devices:detail', [self.device.pk]),
                           ('users:detail', [self.person.pk]), ('devices:list', []), ('users:groups', [])]:
            with self.subTest(name):
                response = self.client.get(reverse(name, args=args))
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'data-bs-target="#confirmModal"')
                self.assertNotContains(response, '>Add device<')


class SetupLinks(AppTest):
    def setUp(self):
        super().setUp()
        self.client.post(reverse('devices:send_link', args=[self.device.pk]))
        self.link  = re.search(r'/connect/\S+', mail.outbox[-1].body)[0]
        self.phone = Client()

    def test_opening_the_link_does_not_use_it_up(self):
        for _ in range(2):
            response = self.phone.get(self.link)
            self.assertContains(response, 'Continue')
            self.assertNotContains(response, 'data:image')

    def test_config_is_shown_once_and_only_in_that_browser(self):
        self.assertContains(self.phone.post(self.link, follow=True), 'data:image/png')
        download = self.phone.get(self.link + 'download/')
        self.assertContains(download, 'PrivateKey = ')
        self.assertContains(download, f'Address = {self.device.ip_address}/32')
        other = Client()
        self.assertEqual(other.get(self.link).status_code, 410)
        self.assertEqual(other.post(self.link).status_code, 410)
        self.assertEqual(other.get(self.link + 'download/').status_code, 410)

    def test_link_is_not_used_up_when_there_is_no_config(self):
        ServerConfig.objects.update(public_key='')
        self.assertEqual(self.phone.post(self.link).status_code, 409)
        ServerConfig.objects.update(public_key='KEY')
        self.assertContains(self.phone.post(self.link, follow=True), 'data:image/png')

    def test_unused_link_gives_no_download(self):
        self.assertEqual(self.phone.get(self.link + 'download/').status_code, 410)

    def test_revoked_device_blocks_an_open_link(self):
        self.phone.post(self.link)
        self.client.post(reverse('devices:revoke', args=[self.device.pk]))
        self.assertEqual(self.phone.get(self.link).status_code, 410)
        self.assertEqual(self.phone.get(self.link + 'download/').status_code, 410)

    def test_new_link_cancels_the_old_one(self):
        self.client.post(reverse('devices:send_link', args=[self.device.pk]))
        self.assertEqual(self.phone.get(self.link).status_code, 410)


class Portal(AppTest):
    def test_login_link_works_once_and_shows_only_own_devices(self):
        create_device('Secret box', 'server', self.server)
        browser = Client()
        browser.post(reverse('portal:login'), {'email': 'JANE@example.com'})
        link = re.search(r'/portal/verify/\S+', mail.outbox[-1].body)[0]
        self.assertContains(browser.get(link), 'Continue')
        page = browser.post(link, follow=True)
        self.assertContains(page, 'Laptop')
        self.assertNotContains(page, 'Secret box')
        self.assertRedirects(Client().post(link), reverse('portal:login'), fetch_redirect_response=False)

        self.assertContains(browser.post(reverse('portal:config', args=[self.device.pk]), follow=True), 'Continue')
        stranger = Device.objects.get(name='Secret box')
        self.assertEqual(browser.post(reverse('portal:config', args=[stranger.pk])).status_code, 404)

    def test_unknown_and_suspended_addresses_get_no_mail(self):
        VPNUser.objects.update(status=VPNUser.Status.SUSPENDED)
        for email in ('nobody@example.com', 'jane@example.com'):
            self.assertContains(Client().post(reverse('portal:login'), {'email': email}), 'Check your email')
        self.assertEqual(mail.outbox, [])

    def test_suspension_ends_an_open_session(self):
        browser = Client()
        browser.post(reverse('portal:verify', args=[create_magic_link('jane@example.com').token]))
        self.assertEqual(browser.get(reverse('portal:dashboard')).status_code, 200)
        VPNUser.objects.update(status=VPNUser.Status.SUSPENDED)
        self.assertEqual(browser.get(reverse('portal:dashboard')).status_code, 302)


class Accounts(AppTest):
    def test_login_is_blocked_after_ten_failures(self):
        browser, url = Client(), reverse('accounts:login')
        for _ in range(10):
            browser.post(url, {'email': 'net@example.com', 'password': 'wrong'})
        response = browser.post(url, {'email': 'net@example.com', 'password': 'a long password 1'})
        self.assertContains(response, 'Too many failed attempts')

    def test_login_returns_to_the_page_but_never_to_another_site(self):
        url  = reverse('accounts:login')
        data = {'email': 'net@example.com', 'password': 'a long password 1'}
        self.assertRedirects(Client().post(url, {**data, 'next': '/devices/'}), '/devices/', fetch_redirect_response=False)
        response = Client().post(url, {**data, 'next': 'https://evil.example'})
        self.assertRedirects(response, reverse('accounts:dashboard'), fetch_redirect_response=False)

    def test_super_admin_cannot_lock_themselves_out(self):
        self.client.force_login(self.super_admin)
        self.client.post(reverse('accounts:admin_edit', args=[self.super_admin.pk]), {
            'full_name': 'Super', 'email': 'super@example.com', 'role': Account.Role.READ_ONLY,
        })
        self.super_admin.refresh_from_db()
        self.assertTrue(self.super_admin.is_superuser)
        self.assertEqual(self.super_admin.role, Account.Role.SUPER_ADMIN)

    def test_network_admin_cannot_manage_admins(self):
        for name in ('accounts:admin_list', 'accounts:admin_add', 'accounts:activity'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 302)


class Overview(AppTest):
    def test_worst_alerts_come_first_and_the_rest_are_folded(self):
        items = [('note', 'n1', '', '/'), ('warn', 'w1', '', '/'), ('fault', 'f1', '', '/'), ('fault', 'f2', '', '/')]
        for extra, shown, folded in (([], 4, 0), ([('warn', 'w2', '', '/')], 3, 2)):
            with patch('apps.accounts.views._attention', return_value=items + extra):
                page = self.client.get(reverse('accounts:dashboard'))
            self.assertEqual((len(page.context['attention']), len(page.context['attention_more'])), (shown, folded))

    def test_a_failed_server_is_listed_above_a_warning(self):
        self.server.provisioning_status = ServerConfig.ProvisioningStatus.FAILED
        self.server.save()
        with patch('apps.accounts.views.monitor_is_late', return_value=True):
            page = self.client.get(reverse('accounts:dashboard'))
        self.assertEqual([item[0] for item in page.context['attention']][:2], ['fault', 'warn'])


class SetupLinkInABrowser(AppTest):
    def test_the_page_lets_the_browser_say_where_the_button_was_pressed(self):
        # With "no-referrer" browsers send "Origin: null", and the button is refused
        url = reverse('invites:redeem', args=[DeviceInvite.objects.create(device=self.device).token])
        browser = Client(enforce_csrf_checks=True)
        page = browser.get(url)
        self.assertEqual(page.headers['Referrer-Policy'], 'same-origin')
        data = {'csrfmiddlewaretoken': page.cookies['csrftoken'].value}
        done = browser.post(url, data, headers={'origin': 'http://testserver'}, follow=True)
        self.assertContains(done, 'Install WireGuard')

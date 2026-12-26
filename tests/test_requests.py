from unittest import mock

from django.core import mail
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.models import Account
from apps.devices.models import Device, DeviceRequest
from apps.server.models import ServerConfig
from apps.users.models import VPNUser

from .base import AppTest


class DeviceRequests(AppTest):
    def setUp(self):
        super().setUp()
        self.portal = self.sign_in(self.person)

    def sign_in(self, person):
        client = Client()
        session = client.session
        session['portal_user_id'] = str(person.pk)
        session.save()
        return client

    def ask(self, name='New phone', client=None, **extra):
        return (client or self.portal).post(
            reverse('portal:request'), {'name': name, 'device_type': 'phone', 'note': 'Old one broke', **extra}, follow=True
        )

    def answer(self, action, item, client=None, **data):
        return (client or self.client).post(reverse(f'devices:request_{action}', args=[item.pk]), data, follow=True)

    def test_from_request_to_setup(self):
        self.assertContains(self.ask(), 'Waiting for an answer')
        item = DeviceRequest.objects.get()
        # Everyone who can approve hears about it, and nobody else
        self.assertEqual(mail.outbox[0].subject, '[VPN Manager] Jane asks for a device')
        self.assertEqual(sorted(mail.outbox[0].to), ['net@example.com', 'super@example.com'])
        self.assertIn('http://testserver/devices/requests/', mail.outbox[0].body)
        self.assertContains(self.client.get(reverse('accounts:dashboard')), '1 device request waiting')

        page = self.answer('approve', item)
        self.assertContains(page, 'New phone can connect now')
        item.refresh_from_db()
        self.assertEqual((item.status, item.decided_by, item.device.user, item.device.device_type),
                         ('approved', self.net_admin, self.person, 'phone'))
        self.assertTrue(self.on_server(item.device))
        self.assertEqual(mail.outbox[-1].to, ['jane@example.com'])
        page = self.portal.get(reverse('portal:dashboard'))
        self.assertContains(page, 'New phone')
        self.assertNotContains(page, 'My requests')

    def test_answered_only_once(self):
        self.ask()
        item = DeviceRequest.objects.get()
        self.answer('approve', item)
        self.assertContains(self.answer('approve', item), 'already answered')
        self.assertContains(self.answer('decline', item), 'already answered')
        self.assertContains(self.answer('review', item), 'already answered')
        self.assertEqual(Device.objects.filter(name='New phone').count(), 1)
        self.assertEqual(DeviceRequest.objects.get().status, 'approved')

    def test_declined_with_a_reason(self):
        self.ask()
        self.answer('decline', DeviceRequest.objects.get(), answer='Use the <old> one')
        self.assertIn('Reason: Use the <old> one', mail.outbox[-1].body)
        self.assertContains(self.portal.get(reverse('portal:dashboard')), 'Use the &lt;old&gt; one')
        self.assertFalse(Device.objects.filter(name='New phone').exists())

    def test_admin_chooses_when_the_server_is_not_clear(self):
        ServerConfig.objects.create(name='Second', ssh_host='192.0.2.9', public_ip='192.0.2.9')
        # Jane already uses Hub, so there is nothing to choose for her
        self.ask()
        self.answer('approve', DeviceRequest.objects.get())
        self.assertEqual(Device.objects.get(name='New phone').server, self.server)
        # Someone without a device could go to either
        bob = VPNUser.objects.create(email='bob@example.com', full_name='Bob')
        self.ask('Laptop of Bob', self.sign_in(bob))
        item = DeviceRequest.objects.get(user=bob)
        self.assertContains(self.answer('approve', item), 'Approve Laptop of Bob')
        self.assertEqual(DeviceRequest.objects.get(user=bob).status, 'waiting')
        self.answer('review', item, name='Bob 1', device_type='laptop', server=self.server.pk)
        self.assertEqual(Device.objects.get(user=bob).name, 'Bob 1')

    def test_waits_again_when_no_device_could_be_made(self):
        self.ask()
        with mock.patch('apps.devices.views.create_device', side_effect=ValueError('No free addresses.')):
            self.assertContains(self.answer('approve', DeviceRequest.objects.get()), 'No free addresses.')
        self.assertEqual(DeviceRequest.objects.get().status, 'waiting')

    def test_limits_and_taking_back(self):
        for i in range(4):
            page = self.ask(f'Phone {i}')
        self.assertContains(page, 'already have 3 requests')
        self.assertEqual(DeviceRequest.objects.count(), 3)
        # Taking one back makes room, but not for a flood of emails
        for i in range(20):
            item = DeviceRequest.objects.filter(status='waiting').first()
            if item:
                self.portal.post(reverse('portal:request_cancel', args=[item.pk]))
            self.ask(f'Again {i}')
        self.assertEqual(DeviceRequest.objects.count(), 10)
        self.assertEqual(len(mail.outbox), 10)

    def test_who_may_do_what(self):
        self.ask()
        item  = DeviceRequest.objects.get()
        other = self.sign_in(VPNUser.objects.create(email='eve@example.com', full_name='Eve'))
        self.assertEqual(other.post(reverse('portal:request_cancel', args=[item.pk])).status_code, 404)
        self.assertRedirects(Client().get(reverse('portal:request')), reverse('portal:login'))
        self.client.force_login(self.read_only)
        self.assertNotContains(self.client.get(reverse('devices:requests')), 'Decline New phone')
        for action in ('approve', 'decline', 'review'):
            self.answer(action, item)
        self.answer('approve', item, client=Client())
        self.assertEqual(DeviceRequest.objects.get().status, 'waiting')
        self.ask('A server', device_type='server')
        self.assertEqual(DeviceRequest.objects.count(), 1)

    def test_suspended_person_gets_nothing(self):
        self.ask()
        VPNUser.objects.filter(pk=self.person.pk).update(status='suspended')
        self.assertContains(self.answer('approve', DeviceRequest.objects.get()), 'is suspended')
        self.assertFalse(Device.objects.filter(name='New phone').exists())
        self.assertRedirects(self.portal.get(reverse('portal:request')), reverse('portal:login'))

    @override_settings(EMAIL_THROUGH='')
    def test_works_without_email(self):
        self.ask()
        self.assertContains(self.answer('approve', DeviceRequest.objects.get()), 'Email is not set up')
        self.assertEqual(mail.outbox, [])

    def test_failing_email_does_not_stop_a_request(self):
        Account.objects.create_user('invited@example.com', full_name='Invited', is_staff=True)
        with mock.patch('apps.devices.requests.send_mail', side_effect=OSError('down')) as send:
            self.assertContains(self.ask(), 'was sent')
        self.assertNotIn('invited@example.com', send.call_args.args[3])
        self.assertEqual(DeviceRequest.objects.count(), 1)

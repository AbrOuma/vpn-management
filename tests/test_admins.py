import re
from datetime import timedelta
from unittest import mock

from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import mail
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Account, AuditLog

from .base import AppTest

NEW = 'another long password 2'


class Invitations(AppTest):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.super_admin)

    def invite(self, email='Eve@Example.com', role='network_admin'):
        page = self.client.post(reverse('accounts:admin_add'), {'full_name': 'Eve', 'email': email, 'role': role})
        return Account.objects.get(email__iexact=email), page.context['link'].replace('http://testserver', '')

    def choose(self, link, password=NEW, again=None, client=None):
        return (client or Client()).post(link, {'password': password, 'again': again or password}, follow=True)

    def can_sign_in(self, email='eve@example.com', password=NEW):
        client = Client()
        client.post(reverse('accounts:login'), {'email': email, 'password': password})
        return client.get(reverse('accounts:dashboard')).status_code == 200

    def test_invited_admin_chooses_the_password(self):
        account, link = self.invite()
        self.assertTrue(account.is_invited)
        self.assertEqual((account.is_staff, account.is_superuser), (True, False))
        self.assertIn(link, mail.outbox[0].body)
        self.assertContains(self.client.get(reverse('accounts:admin_list')), 'Invited')
        self.choose(link)
        self.assertTrue(self.can_sign_in())
        self.assertTrue(self.can_sign_in('EVE@example.com'))
        self.assertTrue(AuditLog.objects.filter(action='Invitation Accepted', target='Eve').exists())

    def test_link_works_once(self):
        _, link = self.invite()
        self.choose(link)
        self.assertEqual(self.choose(link, 'a third long password 3').status_code, 404)
        self.assertFalse(self.can_sign_in(password='a third long password 3'))

    def test_new_invitation_replaces_the_old_one(self):
        account, old = self.invite()
        page = self.client.post(reverse('accounts:admin_link', args=[account.pk]))
        self.assertEqual(Client().get(old).status_code, 404)
        self.assertEqual(Client().get(page.context['link']).status_code, 200)

    def test_link_expires_after_two_days(self):
        _, link = self.invite()
        for hours, status in ((47, 200), (49, 404)):
            later = timezone.now().replace(tzinfo=None) + timedelta(hours=hours)
            with mock.patch.object(PasswordResetTokenGenerator, '_now', lambda self: later):
                self.assertEqual(Client().get(link).status_code, status)

    def test_link_stops_when_the_account_is_deactivated(self):
        account, link = self.invite()
        self.client.post(reverse('accounts:admin_deactivate', args=[account.pk]))
        self.assertEqual(Client().get(link).status_code, 404)

    def test_weak_or_different_passwords_are_refused(self):
        account, link = self.invite()
        self.assertContains(self.choose(link, 'short'), 'at least 12')
        self.assertContains(self.choose(link, NEW, NEW + 'x'), 'The two passwords are different')
        account.refresh_from_db()
        self.assertTrue(account.is_invited)

    def test_changed_link_does_not_open_another_account(self):
        _, link = self.invite()
        other   = re.sub(r'password/[^/]+/', 'password/MQ/', link)
        for bad in (other, link[:-3] + 'x/', '/accounts/password/!!/abc/'):
            self.assertEqual(Client().get(bad).status_code, 404)

    def test_same_email_with_other_capitals_is_refused(self):
        self.invite()
        page = self.client.post(reverse('accounts:admin_add'), {'full_name': 'E', 'email': 'EVE@example.com', 'role': 'read_only'})
        self.assertContains(page, 'Another admin already has this email')

    def test_opening_a_link_signs_the_current_person_out(self):
        _, link = self.invite()
        self.choose(link, client=self.client)
        self.assertEqual(self.client.get(reverse('accounts:dashboard')).status_code, 302)

    def test_link_is_shown_when_the_email_fails(self):
        with mock.patch('apps.accounts.password_links.send', side_effect=ValueError('odd')):
            page = self.client.post(reverse('accounts:admin_add'), {'full_name': 'Eve', 'email': 'eve@example.com', 'role': 'read_only'})
        self.assertContains(page, 'The email was not sent')
        self.assertEqual(Client().get(page.context['link']).status_code, 200)

    def test_only_super_admins_can_invite_or_create_links(self):
        for account in (self.net_admin, self.read_only):
            self.client.force_login(account)
            self.client.post(reverse('accounts:admin_add'), {'full_name': 'Eve', 'email': 'eve@example.com', 'role': 'super_admin'})
            self.client.post(reverse('accounts:admin_link', args=[self.super_admin.pk]))
        self.assertFalse(Account.objects.filter(email='eve@example.com').exists())
        self.assertEqual(mail.outbox, [])


class OwnPassword(AppTest):
    def test_everyone_can_change_their_own_password(self):
        other = Client()
        for client in (self.client, other):
            client.force_login(self.read_only)
        url = reverse('accounts:password_change')
        page = self.client.post(url, {'current': 'wrong', 'password': NEW, 'again': NEW})
        self.assertContains(page, 'not your current password')
        self.client.post(url, {'current': 'a long password 1', 'password': NEW, 'again': NEW})
        self.read_only.refresh_from_db()
        self.assertTrue(self.read_only.check_password(NEW))
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(other.get(url).status_code, 302)

    def test_forgotten_password(self):
        self.client.logout()
        url = reverse('accounts:password_forgotten')
        answers = [self.client.post(url, {'email': e}).content.decode() for e in ('nobody@example.com', self.net_admin.email)]
        strip = lambda html: re.sub(r'value="[^"]*"|nonce="[^"]*"|<strong>\S+@\S+</strong>', '', html)
        self.assertEqual(strip(answers[0]), strip(answers[1]))
        self.assertEqual([m.to for m in mail.outbox], [[self.net_admin.email]])
        link = re.search(r'http\S+', mail.outbox[0].body)[0]
        self.client.post(link, {'password': NEW, 'again': NEW})
        self.net_admin.refresh_from_db()
        self.assertTrue(self.net_admin.check_password(NEW))

    def test_forgotten_password_cannot_flood_a_mailbox(self):
        self.client.logout()
        for _ in range(15):
            self.client.post(reverse('accounts:password_forgotten'), {'email': self.net_admin.email})
        self.assertEqual(len(mail.outbox), 10)

    @override_settings(EMAIL_THROUGH='')
    def test_without_email_the_page_says_who_to_ask(self):
        self.client.logout()
        self.assertContains(self.client.get(reverse('accounts:password_forgotten')), 'Ask a Super Admin')

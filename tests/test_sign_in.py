import smtplib
from unittest import mock

from django.core import mail
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.accounts import two_step
from apps.accounts.first_admin import setup_code
from apps.accounts.models import Account
from django.core.cache import cache

from .base import AppTest

PASSWORD = 'a long password 1'


class Codes(SimpleTestCase):
    def test_official_examples(self):
        """RFC 6238, appendix B, shortened to 6 digits."""
        secret = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'
        for at, code in [(59, '287082'), (1111111109, '081804'), (1234567890, '005924'), (20000000000, '353130')]:
            self.assertEqual(two_step.code_at(secret, at // 30), code)


class TwoStep(AppTest):
    def setUp(self):
        super().setUp()
        self.now = 1_800_000_000
        patch = mock.patch('apps.accounts.two_step.time.time', lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)
        self.secret = two_step.new_secret()
        self.codes  = two_step.turn_on(self.net_admin, self.secret, 0)
        self.client = Client()

    def code(self):
        return two_step.code_at(self.secret, self.now // 30)

    def password(self, client=None):
        return (client or self.client).post(reverse('accounts:login'), {'email': 'net@example.com', 'password': PASSWORD})

    def enter(self, code, client=None):
        return (client or self.client).post(reverse('accounts:login_code'), {'code': code})

    def signed_in(self, client=None):
        return (client or self.client).get(reverse('accounts:dashboard')).status_code == 200

    def test_password_alone_is_not_enough(self):
        self.assertRedirects(self.password(), reverse('accounts:login_code'))
        self.assertFalse(self.signed_in())
        self.enter('000000')
        self.assertFalse(self.signed_in())
        self.enter(self.code())
        self.assertTrue(self.signed_in())

    def test_a_code_works_once(self):
        self.password()
        self.enter(self.code())
        other = Client()
        self.password(other)
        self.enter(self.code(), other)
        self.assertFalse(self.signed_in(other))
        self.now += 30
        self.enter(self.code(), other)
        self.assertTrue(self.signed_in(other))

    def test_a_recovery_code_works_once(self):
        for works in (True, False):
            client = Client()
            self.password(client)
            self.enter(self.codes[0].lower(), client)
            self.assertEqual(self.signed_in(client), works)

    def test_guessing_is_stopped(self):
        self.password()
        for _ in range(10):
            self.enter('000000')
        self.enter(self.code())
        self.assertFalse(self.signed_in())

    def test_code_page_needs_the_password_first(self):
        self.assertRedirects(self.enter(self.code()), reverse('accounts:login'))

    def test_other_ways_in_need_the_code_too(self):
        url  = reverse('api:token')
        body = {'email': 'net@example.com', 'password': PASSWORD}
        self.assertEqual(self.client.post(url, body).status_code, 401)
        self.assertEqual(self.client.post(url, {**body, 'code': self.code()}).status_code, 200)
        self.assertRedirects(self.client.get('/admin/login/'), reverse('accounts:login'))

    def test_turning_off_needs_the_password(self):
        self.client.force_login(self.net_admin)
        self.client.post(reverse('accounts:two_step_off'), {'password': 'wrong'})
        self.net_admin.refresh_from_db()
        self.assertTrue(self.net_admin.totp_enabled)
        self.client.post(reverse('accounts:two_step_off'), {'password': PASSWORD})
        self.net_admin.refresh_from_db()
        self.assertEqual((self.net_admin.totp_enabled, self.net_admin.totp_secret), (False, ''))

    def test_setup_needs_a_working_code(self):
        self.client.force_login(self.super_admin)
        page   = self.client.get(reverse('accounts:two_step_setup'))
        secret = page.context['secret'].replace(' ', '')
        self.client.post(reverse('accounts:two_step_setup'), {'code': '000000'})
        self.super_admin.refresh_from_db()
        self.assertFalse(self.super_admin.totp_enabled)
        page = self.client.post(reverse('accounts:two_step_setup'), {'code': two_step.code_at(secret, self.now // 30)})
        self.assertEqual(len(page.context['codes']), 10)
        self.super_admin.refresh_from_db()
        self.assertTrue(self.super_admin.totp_enabled)
        self.assertNotIn(secret, self.super_admin.totp_secret)

    def test_super_admin_can_reset_it(self):
        self.client.force_login(self.read_only)
        url = reverse('accounts:admin_reset_two_step', args=[self.net_admin.pk])
        self.client.post(url)
        self.net_admin.refresh_from_db()
        self.assertTrue(self.net_admin.totp_enabled)
        self.client.force_login(self.super_admin)
        self.client.post(url)
        self.net_admin.refresh_from_db()
        self.assertFalse(self.net_admin.totp_enabled)

    @override_settings(REQUIRE_TWO_STEP=True)
    def test_can_be_required_for_everyone(self):
        self.client.force_login(self.super_admin)
        for name in ('accounts:dashboard', 'accounts:admin_list', 'devices:list', 'accounts:settings'):
            self.assertRedirects(self.client.get(reverse(name)), reverse('accounts:two_step_setup'))


class FirstAdmin(TestCase):
    data = {'full_name': 'Ada', 'email': 'ada@example.com', 'password': 'a long password 1'}

    def setUp(self):
        cache.clear()

    def test_needs_the_code_and_works_once(self):
        url = reverse('accounts:first_admin')
        self.assertRedirects(self.client.get(reverse('accounts:login')), url)
        self.client.post(url, {**self.data, 'code': 'AAAA-BBBB-CCCC'})
        self.assertFalse(Account.objects.exists())
        self.assertRedirects(self.client.post(url, {**self.data, 'code': setup_code().lower()}), reverse('accounts:dashboard'))
        self.assertTrue(Account.objects.get().is_superuser)
        other = Client()
        self.assertRedirects(other.post(url, {**self.data, 'email': 'b@example.com', 'code': setup_code()}), reverse('accounts:login'))
        self.assertEqual(Account.objects.count(), 1)


class WithoutEmail(AppTest):
    @override_settings(EMAIL_THROUGH='')
    def test_setup_link_can_be_copied(self):
        page = self.client.get(reverse('devices:detail', args=[self.device.pk]))
        self.assertNotContains(page, 'Email setup link')
        page = self.client.post(reverse('devices:link', args=[self.device.pk]))
        visitor = Client()
        path    = page.context['link'].replace('http://testserver', '')
        visitor.post(path)
        self.assertContains(visitor.get(path), 'QR')
        self.assertEqual(mail.outbox, [])
        self.assertContains(visitor.get(reverse('portal:login')), 'Ask your administrator')


@override_settings(EMAIL_HOST='mail.example.com')
class EmailProblems(AppTest):
    def test_message_says_what_to_fix(self):
        self.client.force_login(self.super_admin)
        refused = Exception('SendGrid API response 401')
        refused.response = mock.Mock(status_code=401)
        limited = OSError('daily limit reached')
        limited.response = mock.Mock(status_code=429)
        for error, text in [
            (limited, 'answered: daily limit reached'), (refused, 'does not accept the API key'), (ConnectionRefusedError('refused'), 'cannot be reached'),
            (smtplib.SMTPAuthenticationError(535, b'no'), 'Gmail needs an app password'), (ValueError('odd'), 'odd'),
        ]:
            with self.subTest(error=error), mock.patch('apps.accounts.views.send_mail', side_effect=error):
                self.assertContains(self.client.post(reverse('accounts:email_test'), follow=True), text)

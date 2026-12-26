from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse

from apps.accounts.branding import app_name, sender
from apps.accounts.models import Branding
from apps.accounts.two_step import setup_uri

from .base import AppTest

SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 50


class NameAndLogo(AppTest):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.super_admin)
        self.url = reverse('accounts:branding')

    def save(self, name='Acme & Sons', data=None, **extra):
        if data is not None:
            extra['new_logo'] = SimpleUploadedFile('logo.any', data)
        return self.client.post(self.url, {'name': name, **extra}, follow=True)

    def test_name_is_used_everywhere(self):
        self.assertEqual(app_name(), 'VPN Manager')
        self.save()
        self.assertContains(Client().get(reverse('accounts:login')), 'Acme &amp; Sons', 2)
        self.assertContains(self.client.get(reverse('accounts:dashboard')), '<title>Overview - Acme &amp; Sons</title>')
        self.assertContains(self.client.get(reverse('server:add')), ' - Acme &amp; Sons</title>')
        self.assertIn('issuer=Acme%20%26%20Sons', setup_uri(self.super_admin, 'A' * 32))
        self.client.post(reverse('accounts:email_test'))
        self.assertEqual(mail.outbox[-1].from_email, 'Acme & Sons <vpn@example.com>')

    @override_settings(DEFAULT_FROM_EMAIL='IT desk <it@example.com>')
    def test_a_sender_name_from_the_settings_stays(self):
        self.assertEqual(sender(), 'IT desk <it@example.com>')

    def test_logo_is_shown_without_signing_in_and_cannot_run_scripts(self):
        self.assertEqual(Client().get(reverse('logo')).status_code, 404)
        self.save(data=SVG)
        page = Client().get(reverse('accounts:login'))
        self.assertContains(page, '/logo?v=')
        self.assertNotContains(page, 'logo.svg')
        image = Client().get(reverse('logo'))
        self.assertEqual((image.content, image.headers['Content-Type']), (SVG, 'image/svg+xml'))
        self.assertIn('sandbox', image.headers['Content-Security-Policy'])
        # A new name keeps the logo, and the original one can come back
        self.save(name='Other', remove_logo='False')
        self.assertEqual(Client().get(reverse('logo')).content, SVG)
        self.save(name='Other', remove_logo='True')
        self.assertEqual(Client().get(reverse('logo')).status_code, 404)

    def test_other_files_are_refused(self):
        self.save(data=PNG)
        for data, message in (
            (b'<html><script>x</script></html>', 'not an SVG'), (b'GIF89a...', 'not an SVG'), (PNG + b'0' * 400_000, 'The limit is 300 KB'),
        ):
            self.assertContains(self.save(data=data, remove_logo='False'), message)
        self.assertEqual(bytes(Branding.objects.get().logo), PNG)

    def test_only_super_admins(self):
        self.client.force_login(self.net_admin)
        self.save(name='Mine')
        self.assertEqual(app_name(), 'VPN Manager')
        self.assertNotContains(self.client.get(reverse('accounts:settings')), 'Name and logo')

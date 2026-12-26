import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import requests
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

# In two parts, so scanners for leaked keys do not take it for a real one
KEY = 're_' + 'AbCdEf12_34567890abcdefgh'
OLD = '# my settings\r\nDATABASE_URL=postgres://a:b=c@host/db\r\nDEFAULT_FROM_EMAIL=old@example.com\r\nSENDGRID_API_KEY=x\r\nDEFAULT_FROM_EMAIL=twice@example.com'


def answer(status, **body):
    response = requests.Response()
    response.status_code = status
    response._content    = json.dumps(body).encode()
    return response


class SetupEmail(SimpleTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.env = Path(folder.name) / '.env'
        self.env.write_bytes(OLD.encode())

    def run_it(self, response, keys=(KEY,)):
        out = StringIO()
        with (
            override_settings(BASE_DIR=self.env.parent),
            mock.patch('apps.accounts.management.commands.setup_email.getpass', side_effect=keys),
            mock.patch('builtins.input', side_effect=['not an email', 'vpn@vpn.example.com', 'me@example.com']),
            mock.patch('requests.Session.request', return_value=response) as request,
        ):
            try:
                call_command('setup_email', stdout=out)
            finally:
                self.sent = request
                self.assertNotIn(KEY, out.getvalue())
        return out.getvalue()

    def test_saves_the_two_settings_and_leaves_the_rest(self):
        text = self.run_it(answer(200, id='1'), keys=['\x16', 'SG.something', f' {KEY} '])
        self.assertIn('right-click, not Ctrl+V', text)
        self.assertIn('not a Resend key', text)
        self.assertEqual(self.env.read_bytes().decode(), (
            '# my settings\r\nDATABASE_URL=postgres://a:b=c@host/db\r\nDEFAULT_FROM_EMAIL=vpn@vpn.example.com\r\n'
            f'SENDGRID_API_KEY=x\r\nRESEND_API_KEY={KEY}\r\n'
        ))
        self.assertEqual([p.name for p in self.env.parent.iterdir()], ['.env'])
        self.assertEqual(self.sent.call_args.kwargs['headers']['Authorization'], f'Bearer {KEY}')

    def test_nothing_is_saved_when_resend_refuses(self):
        for status, message, hint in (
            (401, 'API key is invalid', 'Create a new one in Resend'),
            (403, 'The vpn.example.com domain is not verified.', 'is verified in Resend'),
        ):
            with self.assertRaisesMessage(CommandError, hint) as caught:
                self.run_it(answer(status, statusCode=status, message=message, name='validation_error'))
            self.assertNotIn(KEY, str(caught.exception))
            self.assertEqual(self.env.read_bytes().decode(), OLD)

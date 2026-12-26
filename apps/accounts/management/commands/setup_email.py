import os
import re
from getpass import getpass
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage, get_connection
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email

from apps.accounts.email_errors import explain


def save(path: Path, values: dict):
    """Set values in a .env file. Every other line stays exactly as it is."""
    text  = path.read_bytes().decode('utf-8') if path.exists() else ''
    end   = '\r\n' if '\r\n' in text else '\n'
    lines = text.splitlines()
    for name, value in values.items():
        pattern = re.compile(rf'\s*(export\s+)?{re.escape(name)}\s*=')
        places  = [i for i, line in enumerate(lines) if pattern.match(line)]
        if places:
            lines[places[0]] = f'{name}={value}'
            lines = [line for i, line in enumerate(lines) if i not in places[1:]]
        else:
            lines.append(f'{name}={value}')
    # Written beside the file first, so a problem in the middle cannot damage it
    new = path.with_name(path.name + '.new')
    new.write_bytes((end.join(lines) + end).encode('utf-8'))
    os.replace(new, path)


class Command(BaseCommand):
    help = 'Connect the app to Resend: asks for the key, sends a test email and saves the settings when it works'
    requires_system_checks = []

    def handle(self, *args, **options):
        self.stdout.write('You need an API key from https://resend.com/api-keys\n\n')
        self.stdout.write('Paste the key with a right-click, then press Enter. It stays invisible.')
        key    = self.ask_key()
        sender = self.ask_email('Send emails from (an address at the domain you added in Resend): ')
        to     = self.ask_email('Send a test email to (your own address): ')

        self.stdout.write('\nSending ...')
        try:
            EmailMessage(
                'Email works', 'Setup links, sign-in links and alerts will arrive like this one.', sender, [to],
                connection=get_connection('anymail.backends.resend.EmailBackend', api_key=key),
            ).send()
        except Exception as e:
            raise CommandError(f'The test email was not sent, so nothing was saved.\n{explain(e, "Resend", sender)}')

        path = settings.BASE_DIR / '.env'
        try:
            save(path, {'RESEND_API_KEY': key, 'DEFAULT_FROM_EMAIL': sender})
        except OSError:
            self.stdout.write(f'\nThe test email is on its way to {to}. This place cannot save settings, so set')
            self.stdout.write(f'RESEND_API_KEY and DEFAULT_FROM_EMAIL={sender} where your host keeps them.')
            return
        self.stdout.write(self.style.SUCCESS(f'\nSaved. The test email is on its way to {to}.'))
        self.stdout.write('If it is not there in a minute, look in the spam folder. Then restart the app.')

    def ask_key(self) -> str:
        while True:
            key = getpass('API key: ').strip().strip('\'"')
            if re.fullmatch(r're_[\w-]{10,}', key):
                self.stdout.write(f'Received a key with {len(key)} characters.\n\n')
                return key
            # In the old Command Prompt, Ctrl+V sends a control character and not the text
            self.stdout.write(
                'Nothing was pasted. Use a right-click, not Ctrl+V.' if len(key) < 3
                else 'This is not a Resend key. It starts with re_ and has no spaces.'
            )

    def ask_email(self, question: str) -> str:
        while True:
            value = input(question).strip()
            try:
                validate_email(value)
                return value
            except ValidationError:
                self.stdout.write('This is not an email address.')

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.accounts.first_admin import is_needed, setup_code


class Command(BaseCommand):
    help = 'Show the address and code for creating the first admin in the browser'

    def add_arguments(self, parser):
        parser.add_argument('--url', default=settings.PUBLIC_URL or 'http://127.0.0.1:8000')

    def handle(self, *args, url, **options):
        if not is_needed():
            self.stdout.write('An admin exists already. Sign in as usual.')
            return
        line = '-' * 60
        self.stdout.write(
            f'\n{line}\nCreate the first admin in your browser:\n\n'
            f'  Address:     {url.rstrip("/")}/accounts/first-admin/\n'
            f'  Setup code:  {setup_code()}\n{line}\n'
        )

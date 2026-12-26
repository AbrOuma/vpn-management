from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Account
from apps.accounts.two_step import turn_off
from apps.accounts.utils import log_action_system


class Command(BaseCommand):
    help = 'Turn off two-step sign-in for an admin who lost their phone and recovery codes'

    def add_arguments(self, parser):
        parser.add_argument('email')

    def handle(self, *args, email, **options):
        account = Account.objects.filter(email__iexact=email).first()
        if not account:
            raise CommandError(f'No admin has the email {email}.')
        turn_off(account)
        log_action_system('Two-Step Sign-In Reset', account.full_name, 'From the command line')
        self.stdout.write(f'{account.full_name} can sign in with only the password now.')

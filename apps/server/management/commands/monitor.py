import logging
import time

from django.core.management.base import BaseCommand
from django.db import connections

from apps.server.services import run_jobs

logger = logging.getLogger('wireguard')


class Command(BaseCommand):
    help = 'Check every server, send alerts, retry failed changes and end access that has run out'

    def add_arguments(self, parser):
        parser.add_argument(
            '--every', type=int, metavar='SECONDS',
            help='Keep running and repeat. Without it the command runs once, which suits a cron job.',
        )

    def handle(self, *args, every=None, **options):
        while True:
            if not every:
                run_jobs(self.stdout.write)
                return
            try:
                run_jobs(self.stdout.write)
            except Exception:
                # One bad round, such as a database restart, must not end the job
                logger.exception('Background checks failed')
            connections.close_all()
            time.sleep(every)

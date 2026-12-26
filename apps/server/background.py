import logging
import os
import sys
import threading
import time

from django.conf import settings
from django.db import connections

logger = logging.getLogger('wireguard')

EVERY_SECONDS = 60


def start_with_runserver():
    """
    Run the background checks next to `manage.py runserver`, so trying the app
    needs only one window. Servers run "manage.py monitor" as its own process.
    """
    if not settings.MONITOR_IN_PROCESS or 'runserver' not in sys.argv:
        return
    # runserver starts a second process for its automatic reload, and only that one serves pages
    if '--noreload' not in sys.argv and os.environ.get('RUN_MAIN') != 'true':
        return
    threading.Thread(target=_loop, daemon=True).start()


def _loop():
    from .services import run_jobs

    time.sleep(5)
    while True:
        try:
            run_jobs()
        except Exception:
            logger.exception('Background checks failed')
        connections.close_all()
        time.sleep(EVERY_SECONDS)

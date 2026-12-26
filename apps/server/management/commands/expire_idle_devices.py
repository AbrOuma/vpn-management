from .monitor import Command as MonitorCommand


class Command(MonitorCommand):
    help = 'Old name for "monitor". Kept so existing cron jobs still work.'

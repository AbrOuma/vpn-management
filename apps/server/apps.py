from django.apps import AppConfig


class ServerConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.server'

    def ready(self):
        from . import checks  # noqa: F401
        from .background import start_with_runserver
        start_with_runserver()

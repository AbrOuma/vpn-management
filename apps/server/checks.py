from django.conf import settings
from django.core.checks import Warning, register


@register()
def encryption_key_is_set(app_configs, **kwargs):
    if settings.ENCRYPTION_KEY:
        return []
    return [Warning(
        'ENCRYPTION_KEY is not set, so stored keys are protected by SECRET_KEY.',
        hint='Set ENCRYPTION_KEY and run "python manage.py reencrypt_keys". '
             'Until then, changing SECRET_KEY makes every stored key unreadable.',
        id='wireguard.W001',
    )]

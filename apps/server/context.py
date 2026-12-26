from django.conf import settings
from django.utils.functional import SimpleLazyObject


def app_settings(request):
    from apps.accounts import branding
    from apps.devices.models import DeviceRequest

    return {
        'email_works': bool(settings.EMAIL_THROUGH),
        'brand': SimpleLazyObject(branding.for_templates),
        # Only counted on pages that show the menu
        'waiting_requests': SimpleLazyObject(DeviceRequest.objects.filter(status='waiting').count),
    }

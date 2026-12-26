"""The name and logo of the app. Super Admins change them on the Name and logo page."""
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.templatetags.static import static
from django.urls import reverse

from .models import Branding

MAX_LOGO = 300 * 1024


def current() -> Branding:
    return Branding.objects.defer('logo').filter(pk=1).first() or Branding(pk=1)


def app_name() -> str:
    return current().name


def sender() -> str:
    """The From address, with the name of the app unless DEFAULT_FROM_EMAIL already has a name."""
    name, address = parseaddr(settings.DEFAULT_FROM_EMAIL)
    return settings.DEFAULT_FROM_EMAIL if name else formataddr((app_name(), address))


def for_templates() -> dict:
    """"mark" is for small places and light grounds, "logo" is for dark ones."""
    brand = current()
    if brand.logo_type:
        url = f'{reverse("logo")}?v={int(brand.changed_at.timestamp())}'
        return {'name': brand.name, 'own': True, 'mark': url, 'logo': url}
    return {'name': brand.name, 'own': False, 'mark': static('favicon.svg') + '?v=2', 'logo': static('logo.svg')}


def image_type(data: bytes) -> str:
    """The kind of image, read from the content. Empty when it is none that browsers can show safely."""
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    try:
        text = data.decode('utf-8-sig').lstrip()
    except UnicodeDecodeError:
        return ''
    return 'image/svg+xml' if text.startswith('<') and '<svg' in text and text.rstrip().endswith('</svg>') else ''

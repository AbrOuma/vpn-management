"""Devices that people ask for in the user portal."""
import logging
from datetime import timedelta

from django.core.mail import send_mail
from django.utils import timezone

from apps.accounts.branding import app_name, sender
from apps.accounts.models import Account
from apps.server.models import ServerConfig

from .models import DeviceRequest

logger = logging.getLogger('wireguard')

# One person cannot fill the list or the mailbox of the admins
MAX_WAITING = 3
MAX_PER_DAY = 10

WAITING = DeviceRequest.Status.WAITING


def problem_with_asking(vpnuser) -> str:
    """Why this person cannot ask for a device now. Empty when they can."""
    if vpnuser.device_requests.filter(status=WAITING).count() >= MAX_WAITING:
        return f'You already have {MAX_WAITING} requests waiting. Take one back, or wait for an answer.'
    if vpnuser.device_requests.filter(created_at__gt=timezone.now() - timedelta(days=1)).count() >= MAX_PER_DAY:
        return 'You asked for many devices today. Try again tomorrow, or talk to your administrator.'
    return ''


def usual_server(vpnuser):
    """The server this person already uses, or the only one there is. None when an admin has to choose."""
    ready = [s for s in ServerConfig.objects.all() if s.is_ready]
    used  = set(vpnuser.devices.exclude(status='revoked').values_list('server_id', flat=True))
    fits  = [s for s in ready if s.pk in used] or ready
    return fits[0] if len(fits) == 1 else None


def decide(request_pk, status, account, **values) -> bool:
    """Answer a waiting request. False when someone else was faster."""
    return bool(DeviceRequest.objects.filter(pk=request_pk, status=WAITING).update(
        status=status, decided_by=account, decided_at=timezone.now(), **values
    ))


def tell_admins(item, link: str) -> None:
    accounts = [a for a in Account.objects.filter(is_active=True, is_staff=True) if a.can_write and not a.is_invited]
    note     = f'\nNote: {item.note}\n' if item.note else ''
    _send(
        f'[{app_name()}] {item.user.full_name} asks for a device',
        f'{item.user.full_name} ({item.user.email}) would like to use the VPN on a new device.\n\n'
        f'Device: {item.name} ({item.get_device_type_display()})\n{note}\nApprove or decline it here: {link}',
        [a.email for a in accounts],
    )


def tell_person_declined(item) -> None:
    reason = f'\n\nReason: {item.answer}' if item.answer else ''
    _send(
        f'Your request for "{item.name}" was declined',
        f'Hi {item.user.full_name},\n\nyour administrator did not approve VPN access for "{item.name}".{reason}\n\n'
        f'Talk to your administrator if you still need it.',
        [item.user.email],
    )


def _send(subject, text, to):
    if not to:
        return
    try:
        send_mail(subject, text, sender(), to)
    except Exception as e:
        logger.error('Email about a device request was not sent: %s', e)

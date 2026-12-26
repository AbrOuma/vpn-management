import logging
from django.core.mail import send_mail

from apps.accounts.branding import app_name, sender

logger = logging.getLogger('wireguard')


def notify_server_down(server):
    from apps.accounts.models import Account
    superadmins = Account.objects.filter(is_superuser=True, is_active=True)
    emails = [a.email for a in superadmins if a.email]
    if not emails:
        return

    subject = f'[{app_name()}] Server Down: {server.name}'
    message = (
        f'WireGuard on "{server.name}" ({server.ssh_host}) is not answering.\n\n'
        f'{server.health.last_error}\n\n'
        f'Please log in to the dashboard to investigate and restart the service.\n\n'
        f'This is an automated alert from {app_name()}.'
    )

    try:
        send_mail(subject, message, sender(), emails, fail_silently=False)
        logger.info('Downtime alert sent for server %s to %s', server.name, emails)
    except Exception as e:
        logger.error('Failed to send downtime alert for %s: %s', server.name, e)


def notify_server_up(server):
    from apps.accounts.models import Account
    superadmins = Account.objects.filter(is_superuser=True, is_active=True)
    emails = [a.email for a in superadmins if a.email]
    if not emails:
        return

    subject = f'[{app_name()}] Server Recovered: {server.name}'
    message = (
        f'The WireGuard service on server "{server.name}" ({server.ssh_host}) '
        f'is back UP.\n\n'
        f'No further action is required.\n\n'
        f'This is an automated alert from {app_name()}.'
    )

    try:
        send_mail(subject, message, sender(), emails, fail_silently=False)
        logger.info('Recovery alert sent for server %s to %s', server.name, emails)
    except Exception as e:
        logger.error('Failed to send recovery alert for %s: %s', server.name, e)


def notify_device_disabled(device, last_seen, days):
    if not device.user or not device.user.email:
        return

    subject = f'[{app_name()}] Your device "{device.name}" has been disabled'
    message = (
        f'Hi {device.user.full_name},\n\n'
        f'Your VPN device "{device.name}" (IP: {device.ip_address}) has been automatically '
        f'disabled because it did not connect for {days} days.\n\n'
        f'Last connection: {last_seen}\n\n'
        f'If you still need VPN access, please contact your administrator to re-enable it.\n\n'
        f'This is an automated message from {app_name()}.'
    )

    try:
        send_mail(subject, message, sender(), [device.user.email], fail_silently=False)
        logger.info('Device disabled notification sent to %s for device %s', device.user.email, device.name)
    except Exception as e:
        logger.error('Failed to send device disabled notification to %s: %s', device.user.email, e)

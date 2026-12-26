import time

from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET

from apps.accounts.utils import client_ip
from wireguard.errors import WireGuardError

from .models import DeviceInvite
from .services import config_filename, generate_client_config, generate_qr_code

# After the button is pressed, the same browser can see the config for this long
SESSION_KEY     = 'opened_invites'
SETUP_SECONDS   = 30 * 60


def _is_open_here(request, invite):
    opened = request.session.get(SESSION_KEY, {}).get(str(invite.pk), 0)
    return invite.status == DeviceInvite.Status.USED and time.time() - opened < SETUP_SECONDS


def _blocked_reason(invite):
    if not invite.device.has_access:
        return 'This device no longer has VPN access.'
    if invite.status == DeviceInvite.Status.USED:
        return 'This link was already used. It works once, in one browser.'
    if invite.status == DeviceInvite.Status.REVOKED:
        return 'This link was replaced or cancelled.'
    return 'This link has expired.'


def redeem_invite(request, token):
    invite = get_object_or_404(DeviceInvite.objects.select_related('device__user', 'device__server'), token=token)
    device = invite.device

    if device.has_access and _is_open_here(request, invite):
        try:
            config = generate_client_config(device)
        except WireGuardError:
            return _no_store(render(request, 'invites/invalid.html', {
                'reason': 'The configuration for this device is not available.'
            }))
        return _no_store(render(request, 'invites/setup.html', {
            'invite': invite, 'device': device, 'qr_code': generate_qr_code(config),
        }))

    if not invite.is_valid or not device.has_access:
        return render(request, 'invites/invalid.html', {'reason': _blocked_reason(invite)}, status=410)

    if request.method == 'POST':
        # Do not use up the link when there is nothing to show
        try:
            generate_client_config(device)
        except WireGuardError:
            return render(request, 'invites/invalid.html', {
                'reason': 'The configuration for this device is not available yet. Try again later.'
            }, status=409)
        if invite.mark_used(ip_address=client_ip(request)):
            opened = request.session.get(SESSION_KEY, {})
            opened[str(invite.pk)] = int(time.time())
            request.session[SESSION_KEY] = opened
        return redirect('invites:redeem', token=token)

    return _no_store(render(request, 'invites/open.html', {'invite': invite, 'device': device}))


@require_GET
def download_config(request, token):
    """Only for the browser that opened the link, and only while the device has access."""
    invite = get_object_or_404(DeviceInvite.objects.select_related('device__user', 'device__server'), token=token)
    if not invite.device.has_access or not _is_open_here(request, invite):
        return render(request, 'invites/invalid.html', {'reason': _blocked_reason(invite)}, status=410)
    try:
        config = generate_client_config(invite.device)
    except WireGuardError:
        return render(request, 'invites/invalid.html', {
            'reason': 'The configuration for this device is not available.'
        }, status=409)
    response = HttpResponse(config, content_type='text/plain; charset=utf-8')
    response.headers['Content-Disposition'] = f'attachment; filename="{config_filename(invite.device)}"'
    return _no_store(response)


def _no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response

from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.utils import log_action_system
from apps.devices import requests
from apps.devices.forms import DeviceRequestForm
from apps.devices.models import DeviceRequest
from apps.invites.models import DeviceInvite
from apps.server.services import run_in_background
from apps.users.models import MagicLinkToken

from .emails import send_magic_link
from .services import create_magic_link, get_portal_user, portal_login, portal_logout


class PortalLoginForm(forms.Form):
    email = forms.EmailField(
        widget=forms.EmailInput(attrs={
            'autocomplete': 'email',
            'autofocus': True,
        })
    )


def portal_login_view(request):
    """
    Ask for an email address and send a login link to it.
    """
    # Already logged in
    vpnuser = get_portal_user(request)
    if vpnuser:
        return redirect('portal:dashboard')

    form = PortalLoginForm()
    sent = False
    if not settings.EMAIL_THROUGH:
        return render(request, 'portal/login.html', {'no_email': True})

    if request.method == 'POST':
        form = PortalLoginForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data['email']
            token = create_magic_link(email)

            if token:
                login_url = request.build_absolute_uri(reverse('portal:verify', args=[token.token]))
                try:
                    send_magic_link(token.user, login_url)
                except Exception:
                    # Logged by send_magic_link. Telling the visitor would reveal the address exists.
                    pass

            # Always show success - never reveal if email exists
            sent = True

    return render(request, 'portal/login.html', {
        'form': form,
        'sent': sent,
    })


def portal_verify(request, token):
    """
    The link from the email. It shows a button instead of logging in right
    away, because mail scanners open links and would use it up.
    """
    magic = get_object_or_404(MagicLinkToken.objects.select_related('user'), token=token)
    if magic.used or magic.expires_at < timezone.now() or not magic.user.is_active:
        messages.error(request, 'This login link has expired or was already used. Request a new one.')
        return redirect('portal:login')

    if request.method != 'POST':
        return render(request, 'portal/verify.html', {'vpnuser': magic.user})

    won = MagicLinkToken.objects.filter(pk=magic.pk, used=False).update(used=True, used_at=timezone.now())
    if won:
        portal_login(request, magic.user)
    return redirect('portal:dashboard')


def portal_dashboard_view(request):
    """The person's own devices."""
    vpnuser = get_portal_user(request)
    if not vpnuser:
        return redirect('portal:login')
    devices = list(vpnuser.devices.select_related('allocated_ip', 'user').exclude(status='revoked'))
    return render(request, 'portal/dashboard.html', {
        'vpnuser': vpnuser,
        'devices': devices,
        # Answers that said no stay for two weeks. A yes shows up as a device.
        'requests': vpnuser.device_requests.filter(
            Q(status=requests.WAITING) | Q(status=DeviceRequest.Status.DECLINED, decided_at__gt=timezone.now() - timedelta(days=14))
        ),
        'online': sum(device.display_status == 'online' for device in devices),
    })


def portal_request(request):
    """Ask for a new device."""
    vpnuser = get_portal_user(request)
    if not vpnuser:
        return redirect('portal:login')
    problem = requests.problem_with_asking(vpnuser)
    if problem:
        messages.warning(request, problem)
        return redirect('portal:dashboard')
    form = DeviceRequestForm(request.POST or None, instance=DeviceRequest(user=vpnuser))
    if request.method == 'POST' and form.is_valid():
        item = form.save()
        log_action_system('Device Requested', item.name, f'By: {vpnuser.full_name}')
        path = reverse('devices:requests')
        link = f'{settings.PUBLIC_URL}{path}' if settings.PUBLIC_URL else request.build_absolute_uri(path)
        if settings.EMAIL_THROUGH:
            run_in_background(requests.tell_admins, item, link)
        messages.success(request, f'Your request for {item.name} was sent. You see the answer here.')
        return redirect('portal:dashboard')
    return render(request, 'portal/request.html', {'vpnuser': vpnuser, 'form': form})


@require_POST
def portal_request_cancel(request, pk):
    vpnuser = get_portal_user(request)
    if not vpnuser:
        return redirect('portal:login')
    item = get_object_or_404(vpnuser.device_requests, pk=pk)
    if requests.decide(item.pk, DeviceRequest.Status.CANCELLED, None):
        messages.success(request, f'You took back the request for {item.name}.')
    return redirect('portal:dashboard')


@require_POST
def portal_config(request, pk):
    """Create a fresh setup link for the person's own device and open it."""
    vpnuser = get_portal_user(request)
    if not vpnuser:
        return redirect('portal:login')
    device = get_object_or_404(vpnuser.devices.select_related('user'), pk=pk)
    if not device.has_access or not device.has_config:
        messages.error(request, 'This device cannot be set up from here. Ask your administrator.')
        return redirect('portal:dashboard')
    device.invites.filter(status=DeviceInvite.Status.PENDING).update(status=DeviceInvite.Status.REVOKED)
    invite = DeviceInvite.objects.create(device=device)
    return redirect('invites:redeem', token=invite.token)


@require_POST
def portal_logout_view(request):
    portal_logout(request)
    return redirect('portal:login')

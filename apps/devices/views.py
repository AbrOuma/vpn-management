from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.decorators import staff_required, write_required
from apps.accounts.email_errors import explain
from apps.accounts.utils import log_action
from apps.invites.services import config_filename, generate_client_config, generate_qr_code
from apps.server.layout import fieldsets
from apps.server.models import ServerConfig
from apps.server.services import refresh_stale_servers
from wireguard.errors import WireGuardError

from . import requests
from .forms import DeviceEditForm, DeviceForm
from .models import Device, DeviceRequest
from .services import KEEPS_TRYING, create_device, delete_devices, new_setup_link, push, send_setup_link, set_status
from .usage import usage_chart

RELATED = ('user__group', 'allocated_ip', 'server')


def _return_to(request, fallback):
    """Go back to the page the action was started from."""
    target = request.POST.get('next', '')
    if url_has_allowed_host_and_scheme(target, {request.get_host()}, require_https=request.is_secure()):
        return redirect(target)
    return redirect(fallback)


def _base_url(request):
    return request.build_absolute_uri('/').rstrip('/')


@staff_required
def device_list(request):
    refresh_stale_servers()
    return render(request, 'devices/list.html', {
        'devices': Device.objects.select_related(*RELATED),
        'servers': ServerConfig.objects.order_by('name'),
    })


@staff_required
@write_required
def device_add(request):
    form = DeviceForm(request.POST or None, initial={
        'server': request.GET.get('server') or ServerConfig.objects.values_list('pk', flat=True).first(),
        'user': request.GET.get('user'),
    })
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        try:
            device, errors = create_device(
                data['name'], data['device_type'], data['server'], data['user'], data['traffic'], data['access_until']
            )
        except ValueError as e:
            form.add_error('server', str(e))
        else:
            _report_new_device(request, device, errors)
            return redirect('devices:detail', pk=device.pk)
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': 'Add device', 'back': reverse('devices:list'),
        'intro': 'The app creates the keys, picks a free address and gives the device access.',
        'submit': 'Add device', 'working': 'Adding', 'aside': 'What happens next',
        'checklist': [
            'The device can connect as soon as it is added',
            'The owner gets a setup link by email' if settings.EMAIL_THROUGH else 'You get a setup link to send to the owner',
            'Without an owner, open the device to show its QR code',
        ],
        'sections': fieldsets(form, ('', '', ['name', 'device_type', 'server', 'user', 'traffic', 'access_until'])),
    })


def _report_new_device(request, device, errors):
    """Log a new device, say what happened, and email the setup link when it can connect."""
    log_action(request, 'Device Created', device.name, f'Server: {device.server.name}')
    _warn_without_nat(request, device)
    if errors:
        messages.error(request, f'{device.name} was saved but cannot connect yet. {KEEPS_TRYING} {errors[0]}')
        if device.user:
            messages.warning(request, 'The setup link was not emailed. Send it once the server is in sync.')
        return
    messages.success(request, f'{device.name} can connect now.')
    if device.user:
        _email_setup_link(request, device)


def _warn_without_nat(request, device):
    if device.server and device.sends_all_traffic and not device.server.has_nat:
        messages.warning(
            request, f'{device.server.name} has no NAT rule in its PostUp command. '
            'Unless NAT is set up elsewhere, this device will have no internet while connected.'
        )


def _email_setup_link(request, device):
    if not settings.EMAIL_THROUGH:
        messages.info(request, 'Email is not set up, so create a setup link below and send it yourself.')
        return False
    try:
        send_setup_link(device, _base_url(request))
    except Exception as e:
        messages.error(request, f'The setup link could not be emailed to {device.user.email}. {explain(e)}')
        return False
    log_action(request, 'Setup Link Sent', device.name, f'To: {device.user.email}')
    messages.success(request, f'Setup link sent to {device.user.email}.')
    return True


@staff_required
def device_detail(request, pk):
    device = get_object_or_404(Device.objects.select_related(*RELATED), pk=pk)
    if device.server:
        refresh_stale_servers([device.server])
    return render(request, 'devices/detail.html', {
        'device': device, 'invite': device.invites.first(), 'usage': usage_chart([device]),
    })


@staff_required
@write_required
def device_edit(request, pk):
    device = get_object_or_404(Device.objects.select_related(*RELATED), pk=pk)
    form   = DeviceEditForm(request.POST or None, instance=device)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'Device Updated', device.name, f'Server: {device.server.name}' if device.server else '')
        # Routes and the owner's status decide what the server allows
        needs_push = {'extra_allowed_ips', 'user', 'name', 'access_until'} & set(form.changed_data)
        errors     = push([device.server]) if needs_push and device.server else []
        if errors:
            messages.error(request, f'Saved in the app, but NOT on the server yet. {KEEPS_TRYING} {errors[0]}')
        else:
            messages.success(request, f'{device.name} saved.')
        if 'traffic' in form.changed_data:
            messages.warning(request, 'Set up the device again with its new config or QR code to use the new traffic setting.')
        _warn_without_nat(request, device)
        return redirect('devices:detail', pk=pk)
    names = [n for n in ('name', 'device_type', 'user', 'traffic', 'access_until', 'extra_allowed_ips') if n in form.fields]
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': f'Edit {device.name}', 'back': reverse('devices:detail', args=[pk]),
        'intro': f'{device.ip_address} on {device.server.name if device.server else "no server"}',
        'aside': 'Good to know',
        'checklist': [
            'The address and the keys stay the same', 'A new owner gets no email until you send a setup link',
        ],
        'submit': 'Save changes', 'working': 'Saving', 'sections': fieldsets(form, ('', '', names)),
    })


# Access

STATUS_ACTIONS = {
    'enable':  (Device.Status.ACTIVE,   'Enabled',  'can connect'),
    'disable': (Device.Status.DISABLED, 'Disabled', 'can no longer connect'),
    'revoke':  (Device.Status.REVOKED,  'Revoked',  'is permanently blocked'),
}


def _change_status(request, devices, action):
    status, word, result = STATUS_ACTIONS[action]
    skipped = [d for d in devices if d.status == Device.Status.REVOKED and action != 'revoke']
    devices = [d for d in devices if d not in skipped]
    if skipped:
        messages.warning(request, f'Revoking is permanent, so {len(skipped)} revoked device{"s were" if len(skipped) > 1 else " was"} not changed.')
    if not devices:
        return
    errors = set_status(devices, status)
    for device in devices:
        log_action(request, f'Device {word}', device.name, f'Server: {device.server.name}' if device.server else '')
    what = devices[0].name if len(devices) == 1 else f'{len(devices)} devices'
    if errors:
        messages.error(
            request,
            f'{what}: the change is saved in the app but NOT on the server, so access has not changed yet. '
            f'{KEEPS_TRYING} {" ".join(errors)}'
        )
    elif action == 'enable' and all(not d.has_access for d in Device.objects.select_related('user').filter(pk__in=[d.pk for d in devices])):
        messages.warning(request, f'{what} enabled, but still without access. Check the end date and whether the owner is suspended.')
    elif len(devices) == 1:
        messages.success(request, f'{what} {result}.')
    else:
        messages.success(request, f'{what} {word.lower()}.')


def _single_status(action):
    @staff_required
    @write_required
    @require_POST
    def view(request, pk):
        device = get_object_or_404(Device.objects.select_related(*RELATED), pk=pk)
        _change_status(request, [device], action)
        return _return_to(request, reverse('devices:detail', args=[pk]))
    return view


device_enable  = _single_status('enable')
device_disable = _single_status('disable')
device_revoke  = _single_status('revoke')


@staff_required
@write_required
@require_POST
def device_delete(request, pk):
    device = get_object_or_404(Device.objects.select_related(*RELATED), pk=pk)
    name, server = device.name, device.server
    try:
        delete_devices([device])
    except WireGuardError as e:
        messages.error(request, f'{name} was not deleted because the server could not remove it. {e}')
        return redirect('devices:detail', pk=pk)
    log_action(request, 'Device Deleted', name, f'Server: {server.name}' if server else '')
    messages.success(request, f'{name} was deleted and can no longer connect.')
    return _return_to(request, reverse('devices:list'))


@staff_required
@write_required
@require_POST
def device_bulk_action(request):
    action  = request.POST.get('action')
    ids     = [i for i in request.POST.getlist('device_ids') if i]
    devices = list(Device.objects.select_related(*RELATED).filter(pk__in=ids)) if ids else []
    if not devices:
        messages.error(request, 'Select at least one device.')
    elif action == 'delete':
        try:
            names = [(d.name, d.server.name if d.server else '') for d in devices]
            delete_devices(devices)
            for name, server in names:
                log_action(request, 'Device Deleted', name, f'Server: {server}')
            messages.success(request, f'{len(devices)} devices deleted.')
        except WireGuardError as e:
            left = Device.objects.filter(pk__in=ids).count()
            messages.error(request, f'{left} devices were not deleted because their server could not remove them. {e}')
    elif action in STATUS_ACTIONS:
        _change_status(request, devices, action)
    else:
        messages.error(request, 'Unknown action.')
    return _return_to(request, reverse('devices:list'))


# Client configuration

@staff_required
@write_required
@require_POST
def device_send_link(request, pk):
    device = get_object_or_404(Device.objects.select_related(*RELATED), pk=pk)
    if not device.user:
        messages.error(request, 'Choose an owner first.')
    elif not device.has_config:
        messages.error(request, 'This device was imported, so the app does not have its private key.')
    elif not device.has_access:
        messages.error(request, 'This device has no access, so a setup link would not work.')
    else:
        _email_setup_link(request, device)
    return redirect('devices:detail', pk=pk)


@staff_required
@write_required
@require_POST
def device_link(request, pk):
    """Show a setup link to copy, for example into a chat message."""
    device = get_object_or_404(Device.objects.select_related(*RELATED), pk=pk)
    if not device.has_config or not device.has_access:
        messages.error(request, 'This device cannot be set up right now.')
        return redirect('devices:detail', pk=pk)
    invite = new_setup_link(device)
    log_action(request, 'Setup Link Created', device.name, f'Server: {device.server.name}')
    response = render(request, 'devices/link.html', {
        'device': device, 'invite': invite,
        'link': request.build_absolute_uri(reverse('invites:redeem', args=[invite.token])),
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@staff_required
@write_required
@require_POST
def device_config(request, pk):
    """The config holds the private key, so it needs a POST and leaves an audit entry."""
    device = get_object_or_404(Device.objects.select_related(*RELATED), pk=pk)
    try:
        config = generate_client_config(device)
    except WireGuardError as e:
        messages.error(request, str(e))
        return redirect('devices:detail', pk=pk)
    log_action(request, 'Device Config Viewed', device.name, f'Server: {device.server.name}')
    if request.POST.get('download'):
        response = HttpResponse(config, content_type='text/plain; charset=utf-8')
        response.headers['Content-Disposition'] = f'attachment; filename="{config_filename(device)}"'
    else:
        response = render(request, 'devices/config.html', {
            'device': device, 'config': config, 'qr_code': generate_qr_code(config),
        })
    response.headers['Cache-Control'] = 'no-store'
    return response


# Live data

@staff_required
@require_GET
def device_status_poll(request):
    """Everything the open pages update without a reload. Never waits for SSH."""
    servers = ServerConfig.objects.select_related('health_status')
    devices = Device.objects.select_related('user')
    if request.GET.get('server', '').isdigit():
        servers = servers.filter(pk=request.GET['server'])
        devices = devices.filter(server__in=servers)
    refresh_stale_servers(servers)

    rows   = {str(d.pk): _device_row(d) for d in devices}
    states = [r['status'] for r in rows.values()]
    return JsonResponse({
        'devices': rows,
        'counts': {
            'total':   len(states),
            'online':  states.count('online'),
            'blocked': sum(s in ('disabled', 'revoked', 'suspended', 'ended') for s in states),
        },
        'servers': {str(s.pk): _server_row(s) for s in servers},
    })


def _device_row(d):
    return {
        'status':    d.display_status,
        'handshake': int(d.last_contact.timestamp()) if d.last_contact else None,
        'received':  d.bytes_received,
        'sent':      d.bytes_sent,
        'endpoint':  d.endpoint,
        'problem':   d.sync_problem,
    }


def _server_row(s):
    health = s.health
    return {
        'state':     health.state if s.is_ready else s.provisioning_status,
        'online':    health.peers_online,
        'checked':   int(health.checked_at.timestamp()) if health.checked_at else None,
        'checking':  bool(health.refresh_started_at),
        'sync':      health.sync_state,
        'pending':   health.pending_changes,
        'unknown':   len(health.unknown_peers),
        'drift':     health.interface_drift,
        'error':     health.last_error or health.sync_error,
    }


@staff_required
@require_GET
def device_traffic(request, pk):
    device = get_object_or_404(Device.objects.select_related(*RELATED), pk=pk)
    if device.server:
        refresh_stale_servers([device.server])
    return JsonResponse(_device_row(device))


# Devices that people ask for in the user portal

@staff_required
def request_list(request):
    items   = DeviceRequest.objects.select_related('user__group', 'device', 'decided_by')
    waiting = list(items.filter(status=requests.WAITING).order_by('created_at'))
    for item in waiting:
        item.server = requests.usual_server(item.user)
    return render(request, 'devices/requests.html', {
        'waiting': waiting,
        'answered': items.exclude(status__in=[requests.WAITING, DeviceRequest.Status.CANCELLED]).order_by('-decided_at')[:30],
    })


def _create_requested(request, item, name, device_type, server, traffic='', access_until=None):
    """Create the device of a request. Returns it, or None when someone else answered first."""
    if not requests.decide(item.pk, DeviceRequest.Status.APPROVED, request.user):
        messages.info(request, f'"{item.name}" was already answered.')
        return None
    try:
        device, errors = create_device(name, device_type, server, item.user, traffic, access_until)
    except Exception:
        # Nothing was created, so the request waits again
        DeviceRequest.objects.filter(pk=item.pk).update(status=requests.WAITING, decided_by=None, decided_at=None)
        raise
    DeviceRequest.objects.filter(pk=item.pk).update(device=device)
    log_action(request, 'Device Request Approved', device.name, f'For: {item.user.full_name}')
    _report_new_device(request, device, errors)
    return device


@staff_required
@write_required
@require_POST
def request_approve(request, pk):
    """Approve with the usual server and nothing else to fill in."""
    item   = get_object_or_404(DeviceRequest.objects.select_related('user'), pk=pk)
    server = requests.usual_server(item.user)
    if item.status == requests.WAITING and not (server and item.user.is_active):
        return redirect('devices:request_review', pk=pk)
    try:
        _create_requested(request, item, item.name, item.device_type, server)
    except ValueError as e:
        messages.error(request, f'{item.name} was not created. {e}')
    return redirect('devices:requests')


@staff_required
@write_required
def request_review(request, pk):
    """Approve after changing the name, server, traffic or end date."""
    item = get_object_or_404(DeviceRequest.objects.select_related('user'), pk=pk)
    if item.status != requests.WAITING:
        messages.info(request, f'"{item.name}" was already answered.')
        return redirect('devices:requests')
    if not item.user.is_active:
        messages.error(request, f'{item.user.full_name} is suspended. Activate them first, or decline the request.')
        return redirect('devices:requests')
    form = DeviceForm(request.POST or None, initial={
        'name': item.name, 'device_type': item.device_type, 'server': requests.usual_server(item.user),
    })
    del form.fields['user']
    if request.method == 'POST' and form.is_valid():
        data = form.cleaned_data
        try:
            _create_requested(
                request, item, data['name'], data['device_type'], data['server'], data['traffic'], data['access_until']
            )
        except ValueError as e:
            form.add_error('server', str(e))
        else:
            return redirect('devices:requests')
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': f'Approve {item.name}', 'back': reverse('devices:requests'),
        'intro': f'Requested by {item.user.full_name}.' + (f' "{item.note}"' if item.note else ''),
        'submit': 'Approve', 'working': 'Approving', 'aside': 'What happens next',
        'checklist': [
            'The device can connect as soon as it is approved',
            f'{item.user.full_name} gets a setup link by email' if settings.EMAIL_THROUGH
            else f'{item.user.full_name} needs a setup link from you',
        ],
        'sections': fieldsets(form, ('', '', ['name', 'device_type', 'server', 'traffic', 'access_until'])),
    })


@staff_required
@write_required
@require_POST
def request_decline(request, pk):
    item   = get_object_or_404(DeviceRequest.objects.select_related('user'), pk=pk)
    answer = request.POST.get('answer', '').strip()[:200]
    if not requests.decide(item.pk, DeviceRequest.Status.DECLINED, request.user, answer=answer):
        messages.info(request, f'"{item.name}" was already answered.')
        return redirect('devices:requests')
    item.answer = answer
    log_action(request, 'Device Request Declined', item.name, f'For: {item.user.full_name}')
    requests.tell_person_declined(item)
    messages.success(request, f'Request for {item.name} declined.')
    return redirect('devices:requests')

import json

from django.contrib import messages
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.decorators import staff_required, write_required
from apps.accounts.models import AuditLog
from apps.accounts.utils import log_action
from apps.devices.usage import usage_by_device, usage_chart
from wireguard.errors import ConfigProblem, WireGuardError
from wireguard.ip_allocator import IPAllocator
from wireguard.key_manager import decrypt, encrypt
from wireguard.manager import WireGuardManager
from wireguard.parser import ParsedPeer, hide_secrets, parse_config
from wireguard.provisioner import WireGuardProvisioner

from .address_map import build_address_map
from .forms import (
    ConnectServerForm, ProvisionAWSForm, ProvisionExistingForm, ProvisionGCPForm, ServerConfigForm,
    read_service_account,
)
from .layout import fieldsets
from .models import ServerBackup, ServerConfig
from .services import import_peers, refresh_server, refresh_stale_servers

NETWORK_FIELDS = ['interface_name', 'listen_port', 'address', 'mtu', 'dns_servers', 'traffic']


# Servers

@staff_required
def server_list(request):
    refresh_stale_servers()
    servers = ServerConfig.objects.select_related('health_status').annotate(
        device_total=Count('devices')
    ).order_by('name')
    for server in servers:
        server.health
    return render(request, 'server/list.html', {'servers': servers})


@staff_required
def server_overview(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    if server.provisioning_status == ServerConfig.ProvisioningStatus.PROVISIONING:
        return redirect('server:provisioning_progress', pk=pk)
    refresh_stale_servers([server])

    devices = list(server.devices.select_related('user', 'allocated_ip'))
    activity = None
    if request.user.is_superuser:
        activity = AuditLog.objects.select_related('actor').filter(
            Q(target=server.name) | Q(detail__contains=f'Server: {server.name}')
        )[:50]
    return render(request, 'server/overview.html', {
        'server':      server,
        'health':      server.health,
        'devices':     devices,
        'address_map': build_address_map(server, devices),
        'activity':    activity,
        'usage':       usage_chart(server.devices.all()),
        'usage_rows':  usage_by_device(server),
        'backups':     server.backups.defer('content')[:100],
    })


@staff_required
@write_required
def server_add(request):
    form = ConnectServerForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        server = form.save()
        IPAllocator(server).populate_pool()
        log_action(request, 'Server Added', server.name, f'Host: {server.ssh_host}')
        health = refresh_server(server)
        if health.unknown_peers:
            messages.success(request, f'Connected to {server.name}. Import its existing peers next.')
            return redirect(reverse('server:import', args=[server.pk]) + '?from_server=1')
        messages.success(request, f'Connected to {server.name}.')
        return redirect('server:overview', pk=server.pk)
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': 'Connect a running server', 'back': reverse('server:create_choice'),
        'intro': 'The app reads the address, port, keys and commands from the server. It changes nothing there.',
        'submit': 'Connect server', 'working': 'Connecting',
        'sections': fieldsets(
            form,
            ('SSH access', '', ['name', 'ssh_host', 'ssh_port', 'ssh_user', 'ssh_key_file']),
            ('WireGuard', '', ['interface_name', 'public_ip', 'dns_servers', 'traffic']),
        ),
        'checklist': ['The SSH user has passwordless sudo', 'The config is in /etc/wireguard and managed by wg-quick'],
    })


@staff_required
@write_required
def server_setup(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    form   = ServerConfigForm(request.POST or None, request.FILES or None, instance=server)
    if request.method == 'POST' and form.is_valid():
        server = form.save()
        if 'address' in form.changed_data:
            IPAllocator(server).rebuild_pool()
        log_action(request, 'Server Updated', server.name, ', '.join(form.changed_data))
        health = refresh_server(server)
        if not health.reachable:
            messages.warning(request, f'Saved, but the connection failed. {health.last_error}')
        elif health.interface_drift:
            messages.warning(request, 'Saved in the app. Apply the settings on the Configuration tab to use them on the server.')
        else:
            messages.success(request, 'Server settings saved.')
        return redirect(reverse('server:overview', args=[pk]) + '#configuration')
    return render(request, 'partials/form_page.html', {
        'form':  form,
        'title': f'Edit {server.name}',
        'intro': 'Changes are saved in the app first.',
        'aside': 'Good to know',
        'checklist': [
            'Saving does not restart WireGuard', 'Changes to the address, port, MTU or commands wait until you apply them',
            'Everyone reconnects by themselves after that, usually within 20 seconds',
        ],
        'back':  reverse('server:overview', args=[pk]) + '#configuration',
        'submit': 'Save changes',
        'working': 'Saving',
        'sections': fieldsets(
            form,
            ('SSH access', '', ['name', 'ssh_host', 'ssh_port', 'ssh_user', 'ssh_key_file']),
            ('WireGuard', '', ['public_ip', *NETWORK_FIELDS, 'routed_networks', 'post_up', 'post_down']),
            ('Keys', 'Changing the server key disconnects every device until it gets a new config.', [
                'private_key_input', 'public_key',
            ]),
        ),
    })


@staff_required
@write_required
@require_POST
def download_ssh_key(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    if not server.ssh_key_encrypted:
        messages.error(request, 'No SSH key is stored for this server.')
        return redirect('server:overview', pk=pk)
    try:
        content = decrypt(server.ssh_key_encrypted)
    except ConfigProblem as e:
        messages.error(request, str(e))
        return redirect('server:overview', pk=pk)
    log_action(request, 'SSH Key Downloaded', server.name)
    response = HttpResponse(content, content_type='application/octet-stream')
    response.headers['Content-Disposition'] = f'attachment; filename="server-{server.pk}-ssh-key"'
    response.headers['Cache-Control'] = 'no-store'
    return response


# Actions on a running server

def _action(request, pk, work, tab=''):
    """Run something on the server and turn problems into a message."""
    server = get_object_or_404(ServerConfig, pk=pk)
    try:
        work(server)
    except WireGuardError as e:
        messages.error(request, str(e))
    refresh_server(server)
    return redirect(reverse('server:overview', args=[pk]) + tab)


@staff_required
@write_required
@require_POST
def sync_server(request, pk):
    remove_unknown = request.POST.get('remove_unknown') == '1'

    def work(server):
        result = WireGuardManager(server).apply(remove_unknown=remove_unknown, start=True)
        detail = f'{result["peers"]} peers, {result["removed"]} removed'
        log_action(request, 'Server Synced', server.name, detail)
        messages.success(request, f'{server.name} is in sync. {result["peers"]} device{" has" if result["peers"] == 1 else "s have"} access.')
    return _action(request, pk, work)


@staff_required
@write_required
@require_POST
def server_health(request, pk):
    def work(server):
        WireGuardManager(server).start()
        log_action(request, 'Server Started', server.name)
        messages.success(request, f'WireGuard is running on {server.name}.')
    return _action(request, pk, work)


@staff_required
@write_required
@require_POST
def apply_interface(request, pk):
    def work(server):
        WireGuardManager(server).apply_interface()
        log_action(request, 'Server Settings Applied', server.name, 'WireGuard restarted')
        messages.success(request, f'Settings applied. WireGuard was restarted on {server.name}.')
    return _action(request, pk, work, '#configuration')


@staff_required
@write_required
@require_POST
def trust_host_key(request, pk):
    def work(server):
        ServerConfig.objects.filter(pk=server.pk).update(ssh_host_key='')
        server.refresh_from_db()
        log_action(request, 'Server SSH Identity Reset', server.name)
        messages.success(request, 'The next connection records the new SSH identity.')
    return _action(request, pk, work, '#configuration')


@staff_required
@write_required
@require_POST
def repopulate_ip_pool(request, pk):
    def work(server):
        result = IPAllocator(server).rebuild_pool()
        log_action(request, 'IP Pool Rebuilt', server.name, f'{result["added"]} free addresses')
        messages.success(request, f'Address pool rebuilt for {server.network}. {result["added"]} addresses are free.')
    return _action(request, pk, work, '#configuration')


@staff_required
@require_POST
def ajax_refresh(request, pk):
    """Check the server now. Used by the refresh button."""
    server = get_object_or_404(ServerConfig, pk=pk)
    if not server.is_ready:
        return JsonResponse({'error': 'This server is not set up yet.'}, status=400)
    health = refresh_server(server)
    return JsonResponse({'state': health.state, 'error': health.last_error})


# Backups

def _backup(pk, backup_pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    return server, get_object_or_404(ServerBackup, pk=backup_pk, server=server)


@staff_required
def backup_detail(request, pk, backup_pk):
    server, backup = _backup(pk, backup_pk)
    try:
        content = decrypt(backup.content)
        plan    = WireGuardManager(server).restore_plan(backup)
    except ConfigProblem as e:
        messages.error(request, str(e))
        return redirect(reverse('server:overview', args=[pk]) + '#backups')
    return render(request, 'server/backup.html', {
        'server': server, 'backup': backup, 'plan': plan, 'content': hide_secrets(content),
        'settings': _setting_changes(server, plan['config']),
    })


def _setting_changes(server, config) -> list:
    """(name, now, in the backup) for each setting that restoring changes."""
    pairs = [
        ('VPN address', server.address, config.get('address')),
        ('UDP port', str(server.listen_port), config.get('listenport')),
        ('MTU', str(server.mtu), config.get('mtu') or '1420'),
        ('PostUp', server.post_up, '\n'.join(config.interface.get('postup', []))),
        ('PostDown', server.post_down, '\n'.join(config.interface.get('postdown', []))),
    ]
    return [(name, now or 'None', then or 'None') for name, now, then in pairs if now.strip() != then.strip()]


@staff_required
@write_required
@require_POST
def backup_restore(request, pk, backup_pk):
    _, backup = _backup(pk, backup_pk)

    def work(server):
        plan = WireGuardManager(server).restore(backup)
        IPAllocator(ServerConfig.objects.get(pk=server.pk)).rebuild_pool()
        log_action(request, 'Backup Restored', server.name, f'From {backup.created_at:%d %b %Y %H:%M} UTC')
        messages.success(request, f'Backup restored. {len(plan["allowed"])} devices have access. Connected devices reconnect by themselves.')
    return _action(request, pk, work, '#backups')


@staff_required
@write_required
@require_POST
def backup_download(request, pk, backup_pk):
    server, backup = _backup(pk, backup_pk)
    try:
        content = decrypt(backup.content)
    except ConfigProblem as e:
        messages.error(request, str(e))
        return redirect(reverse('server:overview', args=[pk]) + '#backups')
    log_action(request, 'Backup Downloaded', server.name, f'From {backup.created_at:%d %b %Y %H:%M} UTC')
    response = HttpResponse(content, content_type='text/plain; charset=utf-8')
    response.headers['Content-Disposition'] = f'attachment; filename="{server.interface_name}-{backup.created_at:%Y%m%d-%H%M}.conf"'
    response.headers['Cache-Control'] = 'no-store'
    return response


# Import

def _session_key(pk):
    return f'import_peers_{pk}'


@staff_required
@write_required
def import_preview(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    peers, error, source = None, '', ''

    if request.method == 'POST':
        upload = request.FILES.get('config_file')
        if not upload:
            error = 'Choose a config file first.'
        elif upload.size > 5 * 1024 * 1024:
            error = 'This file is too large to be a WireGuard config.'
        else:
            try:
                peers  = parse_config(upload.read().decode()).peers
                source = upload.name
            except UnicodeDecodeError:
                error = 'This file is not a text file.'
    elif request.GET.get('from_server'):
        try:
            peers  = list(WireGuardManager(server).read().peers.values())
            source = server.name
        except WireGuardError as e:
            error = str(e)

    rows = []
    if peers is not None:
        # Encrypted because it can hold preshared keys and sessions are stored in the database
        request.session[_session_key(pk)] = encrypt(json.dumps([vars(p) for p in peers]))
        known = set(server.devices.values_list('public_key', flat=True))
        for peer in peers:
            address, routes = peer.split_address(server.network)
            rows.append({
                'peer': peer, 'address': address, 'routes': ', '.join(routes),
                'known': peer.public_key in known, 'usable': bool(address),
            })
    new = [r for r in rows if not r['known'] and r['usable']]
    return render(request, 'server/import.html', {
        'server': server, 'rows': rows, 'new_count': len(new),
        'read': peers is not None, 'source': source, 'error': error,
    })


@staff_required
@write_required
@require_POST
def import_commit(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    stored = request.session.pop(_session_key(pk), None)
    if not stored:
        messages.error(request, 'The preview expired. Read the peers again.')
        return redirect('server:import', pk=pk)
    result = import_peers(server, [ParsedPeer(**p) for p in json.loads(decrypt(stored))])
    count  = len(result['imported'])
    log_action(request, 'Devices Imported', server.name, f'{count} imported, {len(result["skipped"])} skipped')
    messages.success(request, f'{count} peer{"" if count == 1 else "s"} imported. Existing connections were not touched.')
    problems = [f'{p.name or p.public_key[:12]} {why}' for p, why in result['skipped'] if why != 'already imported']
    if problems:
        messages.warning(request, 'Not imported: ' + '; '.join(problems[:5]))
    refresh_server(server)
    return redirect('server:overview', pk=pk)


# Deletion

def _confirmed(request, server):
    if request.POST.get('confirm_name', '').strip() == server.name:
        return True
    messages.error(request, 'The name did not match. Nothing was deleted.')
    return False


@staff_required
@write_required
@require_POST
def server_delete(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    if not _confirmed(request, server):
        return redirect('server:overview', pk=pk)
    name = server.name
    server.delete()
    log_action(request, 'Server Deleted', name, 'Removed from the app only')
    messages.success(request, f'{name} was removed from the app. The VM was not changed.')
    return redirect('server:list')


@staff_required
@write_required
@require_POST
def server_wipe_peers(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    if not _confirmed(request, server):
        return redirect('server:overview', pk=pk)
    name = server.name
    try:
        removed = WireGuardManager(server).remove_all_peers()
    except WireGuardError as e:
        messages.error(request, f'Nothing was deleted. {e}')
        return redirect('server:overview', pk=pk)
    server.delete()
    log_action(request, 'Server Deleted', name, f'{removed} peers removed from the VM')
    messages.success(request, f'{name} was removed and {removed} peers lost access.')
    return redirect('server:list')


@staff_required
@write_required
@require_POST
def server_destroy_vm(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    if not _confirmed(request, server):
        return redirect('server:overview', pk=pk)
    name, provisioner = server.name, WireGuardProvisioner(server)
    try:
        if server.aws_instance_id:
            access, secret = request.POST.get('aws_access_key'), request.POST.get('aws_secret_key')
            if not access or not secret:
                raise ValueError('Enter both AWS keys.')
            provisioner.destroy_aws_vm(server.aws_instance_id, server.aws_region, access, secret)
        elif server.gcp_instance_name:
            upload = request.FILES.get('sa_json_file')
            if not upload:
                raise ValueError('Choose the service account key file.')
            provisioner.destroy_gcp_vm(
                server.gcp_project_id, server.gcp_zone, server.gcp_instance_name, read_service_account(upload)
            )
        else:
            raise ValueError('This VM was not created by the app.')
    except Exception as e:
        detail = '; '.join(e.messages) if hasattr(e, 'messages') else str(e)
        messages.error(request, f'The VM was not destroyed. {detail}')
        return redirect('server:overview', pk=pk)
    server.delete()
    log_action(request, 'Server Destroyed', name, 'VM permanently destroyed')
    messages.success(request, f'{name} was removed and its VM is being destroyed.')
    return redirect('server:list')


# Setting up new servers

@staff_required
@write_required
def create_choice(request):
    return render(request, 'server/create_choice.html')


def _create_server(form, **extra):
    server = ServerConfig(
        name=form.cleaned_data['name'], ssh_user=form.cleaned_data.get('ssh_user') or 'ubuntu', ssh_key_path='',
        provisioning_status=ServerConfig.ProvisioningStatus.PROVISIONING,
        **form.network_settings(), **extra,
    )
    server.save()
    return server


@staff_required
@write_required
def provision_existing(request):
    form = ProvisionExistingForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        data   = form.cleaned_data
        server = _create_server(
            form, public_ip=data['ssh_host'], ssh_host=data['ssh_host'], ssh_port=data['ssh_port'],
            ssh_key_encrypted=encrypt(data['ssh_key_file']),
        )
        log_action(request, 'Server Provisioning Started', server.name, f'Existing VM: {server.ssh_host}')
        WireGuardProvisioner(server).start_provision_existing_vm()
        return redirect('server:provisioning_progress', pk=server.pk)
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': 'Install WireGuard on a VM', 'back': reverse('server:create_choice'),
        'intro': 'For an empty Debian or Ubuntu VM that you can already reach over SSH.',
        'submit': 'Start setup', 'working': 'Starting',
        'sections': fieldsets(
            form,
            ('SSH access', '', ['name', 'ssh_host', 'ssh_port', 'ssh_user', 'ssh_key_file']),
            ('WireGuard', 'The defaults work for most setups.', NETWORK_FIELDS),
        ),
        'checklist': ['The VM runs Debian or Ubuntu', 'The SSH user has passwordless sudo', 'The UDP port is open in the firewall'],
    })


@staff_required
@write_required
def provision_gcp(request):
    form = ProvisionGCPForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        data   = form.cleaned_data
        server = _create_server(form, gcp_project_id=data['gcp_project_id'], gcp_zone=data['gcp_zone'])
        log_action(request, 'Server Provisioning Started', server.name, f'GCP zone: {data["gcp_zone"]}')
        WireGuardProvisioner(server).start_provision_gcp_vm(
            data['gcp_project_id'], data['gcp_zone'], data['machine_type'], data['service_account_json']
        )
        return redirect('server:provisioning_progress', pk=server.pk)
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': 'Create a VM on Google Cloud', 'back': reverse('server:create_choice'),
        'intro': 'The app creates the VM, opens the UDP port and installs WireGuard.',
        'submit': 'Create VM', 'working': 'Starting',
        'sections': fieldsets(
            form,
            ('Google Cloud', '', ['name', 'gcp_project_id', 'gcp_zone', 'machine_type', 'service_account_json', 'ssh_user']),
            ('WireGuard', 'The defaults work for most setups.', NETWORK_FIELDS),
        ),
        'checklist': [
            'Billing is enabled on the project', 'The Compute Engine API is enabled',
            'The service account has the Compute Instance Admin (v1) role',
            'It also has Compute Security Admin, so the app can open the UDP port',
        ],
    })


@staff_required
@write_required
def provision_aws(request):
    form = ProvisionAWSForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        data   = form.cleaned_data
        server = _create_server(form, aws_region=data['aws_region'])
        log_action(request, 'Server Provisioning Started', server.name, f'AWS region: {data["aws_region"]}')
        WireGuardProvisioner(server).start_provision_aws_vm(
            data['aws_region'], data['instance_type'], data['aws_access_key'], data['aws_secret_key']
        )
        return redirect('server:provisioning_progress', pk=server.pk)
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': 'Create a VM on AWS', 'back': reverse('server:create_choice'),
        'intro': 'The app launches an Ubuntu instance, opens the UDP port and installs WireGuard.',
        'submit': 'Create VM', 'working': 'Starting',
        'sections': fieldsets(
            form,
            ('AWS', '', ['name', 'aws_access_key', 'aws_secret_key', 'aws_region', 'instance_type']),
            ('WireGuard', 'The defaults work for most setups.', NETWORK_FIELDS),
        ),
        'checklist': ['The IAM user can manage EC2', 'The region has a default VPC', 'The region is enabled on your account'],
    })


@staff_required
def provisioning_progress(request, pk):
    server = get_object_or_404(ServerConfig, pk=pk)
    return render(request, 'server/provisioning_progress.html', {'server': server})


@staff_required
@require_GET
def ajax_provisioning_status(request, pk):
    from .services import fail_stuck_provisioning
    fail_stuck_provisioning()
    server = get_object_or_404(ServerConfig, pk=pk)
    return JsonResponse({
        'status': server.provisioning_status, 'log': server.provisioning_log, 'host': server.ssh_host,
    })


@staff_required
@write_required
@require_POST
def retry_setup(request, pk):
    """Run the WireGuard installation again on a VM that already exists."""
    server = get_object_or_404(ServerConfig, pk=pk)
    if server.provisioning_status != ServerConfig.ProvisioningStatus.FAILED or not server.ssh_host:
        messages.error(request, 'There is no VM to retry on. Delete this entry and start again.')
        return redirect('server:provisioning_progress', pk=pk)
    ServerConfig.objects.filter(pk=pk).update(
        provisioning_status=ServerConfig.ProvisioningStatus.PROVISIONING, provisioning_log='',
        provisioning_updated_at=None,
    )
    server.save(update_fields=['updated_at'])
    log_action(request, 'Server Provisioning Retried', server.name)
    server.refresh_from_db()
    WireGuardProvisioner(server).start_provision_existing_vm()
    return redirect('server:provisioning_progress', pk=pk)

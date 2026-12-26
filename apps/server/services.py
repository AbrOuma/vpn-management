import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from wireguard.errors import WireGuardError
from wireguard.manager import WireGuardManager

from .models import JobRun, ServerConfig, ServerHealthStatus

logger = logging.getLogger('wireguard')

STALE_AFTER         = timedelta(seconds=10)
MAX_WAIT            = timedelta(minutes=5)
REFRESH_TIMEOUT     = timedelta(seconds=90)
PROVISIONING_LIMIT  = timedelta(minutes=15)
MONITOR_LATE_AFTER  = timedelta(minutes=15)
USAGE_DAYS_KEPT     = 400


def refresh_server(server) -> ServerHealthStatus:
    """
    Check one server, store the result and send an alert when it goes down or
    recovers. A change that did not reach the server earlier is tried again here.
    """
    from .notifications import notify_server_down, notify_server_up

    health = server.health
    was_up = health.is_up
    fields = {'checked_at': timezone.now(), 'refresh_started_at': None}
    try:
        manager = WireGuardManager(server)
        result  = manager.refresh()
        if _must_push(health, result):
            result = _push_again(manager, health, result)
        pending = result['pending_changes']
        fields.update(
            reachable       = True,
            last_error      = '',
            peers_online    = result['peers_online'],
            unknown_peers   = result['unknown_peers'],
            interface_drift = result['interface_drift'],
            pending_changes = pending,
        )
        # A failed change keeps its message until it worked
        if not ServerHealthStatus.objects.filter(pk=health.pk, retry_at__isnull=False).exists():
            fields['sync_state'] = ServerHealthStatus.Sync.PENDING if pending else ServerHealthStatus.Sync.SYNCED
            if not pending:
                fields['sync_error'] = ''
        running = result['running']
        if not result['installed']:
            fields['last_error'] = 'WireGuard is not installed on this server.'
        elif not result['has_config']:
            fields['last_error'] = f'{server.interface_name}.conf was not found on this server.'
    except Exception as e:
        logger.warning('Check of %s failed: %s', server.name, e)
        running = False
        fields.update(reachable=False, last_error=str(e), peers_online=0)

    failures           = 0 if running else health.failures + 1
    fields['failures'] = failures
    # An unreachable server keeps its last state until a second check fails too
    still_up           = running or (was_up and failures < ServerHealthStatus.FAILURES_BEFORE_DOWN)
    fields['is_up']    = still_up
    if was_up and not still_up:
        fields['alerted_at'] = timezone.now()
    elif not was_up and still_up and health.alerted_at:
        fields['alerted_at'] = None

    # The old value is part of the filter so two checks cannot both send an alert
    changed = ServerHealthStatus.objects.filter(pk=health.pk, is_up=was_up).update(**fields)
    if changed and was_up and not still_up:
        _log('Server Down Detected', server)
        notify_server_down(server)
    elif changed and not was_up and still_up and health.alerted_at:
        _log('Server Recovered', server)
        notify_server_up(server)
    health.refresh_from_db()
    return health


def _must_push(health, result) -> bool:
    """
    Whether the app should correct the server by itself. Other differences are
    only shown, because someone may have changed the server on purpose.
    """
    if not result['has_config'] or not result['installed']:
        return False
    if health.retry_at:
        # A server that just came back is tried right away
        return health.retry_at <= timezone.now() or not health.reachable
    return bool(result['ended'] or result['rules_differ'])


def _push_again(manager, health, result) -> dict:
    from apps.accounts.utils import log_action_system

    try:
        manager.apply()
    except WireGuardError as e:
        logger.warning('Automatic update of %s failed: %s', manager.server.name, e)
        return result
    detail = f'Server: {manager.server.name}'
    for device in result['ended']:
        log_action_system('Access Ended', device.name, f'{detail}. Last day: {device.last_day}')
    if health.retry_at:
        log_action_system('Change Completed', manager.server.name, 'An earlier change reached the server')
    elif result['rules_differ']:
        log_action_system('Group Limits Restored', manager.server.name, 'They were missing or changed on the server')
    return manager.refresh()


def _log(action, server):
    from apps.accounts.utils import log_action_system
    log_action_system(action, server.name, 'Automated health check')


def refresh_stale_servers(servers=None) -> int:
    """
    Start a background check for servers whose data is getting old. Each
    server is claimed in the database first, so many open pages still cause
    only one check.
    """
    fail_stuck_provisioning()
    now     = timezone.now()
    servers = ServerConfig.objects.all() if servers is None else servers
    claimed = []
    for server in servers:
        if not server.is_ready or not server.ssh_host:
            continue
        health = server.health
        # Ask an unreachable server less and less often, so it does not block us as an attacker
        wait = min(STALE_AFTER * 2 ** min(health.failures, 5), MAX_WAIT)
        won = ServerHealthStatus.objects.filter(
            Q(checked_at__isnull=True) | Q(checked_at__lt=now - wait),
            Q(refresh_started_at__isnull=True) | Q(refresh_started_at__lt=now - REFRESH_TIMEOUT),
            pk=health.pk,
        ).update(refresh_started_at=now)
        if won:
            claimed.append(server)
    for server in claimed:
        run_in_background(refresh_server, server)
    return len(claimed)


def run_jobs(write=lambda line: None) -> None:
    """One round of the background work: checks, alerts, retries, end dates and idle devices."""
    from apps.devices.models import DeviceUsage

    fail_stuck_provisioning()
    for server in ServerConfig.objects.order_by('name'):
        if not server.is_ready or not server.ssh_host:
            continue
        health = refresh_server(server)
        detail = f' ({health.last_error})' if health.last_error else f', {health.peers_online} online'
        write(f'{server.name}: {health.state}{detail}')
    for device in expire_idle_devices():
        write(f'Disabled idle device: {device.name}')
    DeviceUsage.objects.filter(day__lt=timezone.localdate() - timedelta(days=USAGE_DAYS_KEPT)).delete()
    JobRun.objects.update_or_create(name='monitor', defaults={'ran_at': timezone.now()})


def monitor_is_late() -> bool:
    return not JobRun.objects.filter(name='monitor', ran_at__gt=timezone.now() - MONITOR_LATE_AFTER).exists()


def run_in_background(function, *args, **kwargs):
    def run():
        try:
            function(*args, **kwargs)
        except Exception:
            logger.exception('Background task failed')
        finally:
            connection.close()

    if getattr(settings, 'RUN_TASKS_INLINE', False):
        return function(*args, **kwargs)
    threading.Thread(target=run, daemon=True).start()


def fail_stuck_provisioning() -> int:
    """A restart of the web app stops running setups. Do not leave them spinning."""
    limit = timezone.now() - PROVISIONING_LIMIT
    return ServerConfig.objects.filter(
        Q(provisioning_updated_at__lt=limit) | Q(provisioning_updated_at__isnull=True, updated_at__lt=limit),
        provisioning_status=ServerConfig.ProvisioningStatus.PROVISIONING,
    ).update(
        provisioning_status=ServerConfig.ProvisioningStatus.FAILED,
    )


def expire_idle_devices() -> list:
    """Disable devices with no connection for IDLE_DEVICE_DAYS. Returns the devices."""
    from apps.accounts.utils import log_action_system
    from apps.devices.models import Device
    from apps.devices.services import set_status

    from .notifications import notify_device_disabled

    days = settings.IDLE_DEVICE_DAYS
    if not days:
        return []
    now, expired = timezone.now(), []
    for server in ServerConfig.objects.select_related('health_status'):
        health = server.health
        # Without a recent check we cannot tell idle devices from missing data
        if not health.is_up or not health.checked_at or now - health.checked_at > timedelta(hours=1):
            continue
        idle = [
            d for d in Device.objects.filter(server=server, status=Device.Status.ACTIVE)
            .select_related('user', 'allocated_ip', 'server')
            if d.has_access and d.last_activity < now - timedelta(days=days)
        ]
        if not idle:
            continue
        errors = set_status(idle, Device.Status.DISABLED)
        for device in idle:
            seen = device.last_contact.strftime('%d %b %Y %H:%M UTC') if device.last_contact else 'Never'
            log_action_system('Device Auto-Disabled', device.name, f'No connection in {days} days. Last: {seen}')
            notify_device_disabled(device, seen, days)
        if errors:
            logger.error('Idle devices were disabled but not removed: %s', '; '.join(errors))
        expired += idle
    return expired



def import_peers(server, peers) -> dict:
    """
    Add peers that already exist on a server as devices. Nothing changes on
    the server. Returns {'imported': [...], 'skipped': [(peer, reason)]}.
    """
    from apps.devices.models import Device
    from wireguard.ip_allocator import IPAllocator
    from wireguard.key_manager import encrypt

    from .models import IPAllocation

    IPAllocator(server).populate_pool()
    imported, skipped = [], []
    for peer in peers:
        address, routes = peer.split_address(server.network)
        existing = Device.objects.filter(public_key=peer.public_key).select_related('server').first()
        if existing:
            where = 'already imported' if existing.server_id == server.pk else f'already on {existing.server}'
            skipped.append((peer, where))
            continue
        if not address:
            skipped.append((peer, f'has no single address inside {server.network}'))
            continue
        with transaction.atomic():
            allocation, _ = IPAllocation.objects.get_or_create(server=server, ip_address=address)
            if Device.objects.filter(allocated_ip=allocation).exists():
                skipped.append((peer, f'{address} belongs to another device'))
                continue
            allocation.status = IPAllocation.Status.ASSIGNED
            allocation.save(update_fields=['status', 'updated_at'])
            imported.append(Device.objects.create(
                server                  = server,
                name                    = peer.name[:100] or f'Imported {address}',
                public_key              = peer.public_key,
                preshared_key_encrypted = encrypt(peer.preshared_key) if peer.preshared_key else '',
                extra_allowed_ips       = ', '.join(routes),
                allocated_ip            = allocation,
                imported                = True,
                on_server               = True,
            ))
    return {'imported': imported, 'skipped': skipped}

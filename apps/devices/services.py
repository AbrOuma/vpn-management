import logging
from collections import defaultdict

from django.db import transaction
from django.utils import timezone

from apps.invites.models import DeviceInvite
from wireguard.errors import WireGuardError
from wireguard.ip_allocator import IPAllocator
from wireguard.key_manager import encrypt, generate_keypair
from wireguard.manager import WireGuardManager

from .models import Device

logger = logging.getLogger('wireguard')

KEEPS_TRYING = 'The app keeps trying until it works.'


def _by_server(devices) -> dict:
    groups = defaultdict(list)
    for device in devices:
        if device.server_id:
            groups[device.server].append(device)
    return groups


def push(servers) -> list:
    """Update each server. Returns one readable error per server that failed."""
    errors = []
    for server in servers:
        try:
            WireGuardManager(server).apply()
        except WireGuardError as e:
            errors.append(str(e))
        except Exception as e:
            logger.exception('Update of server %s failed', server.pk)
            errors.append(f'{server.name}: {e}')
    return errors


def create_device(name, device_type, server, user=None, traffic='', access_until=None) -> tuple:
    """
    Create a device and give it access.
    Returns (device, errors). With errors the device exists but cannot connect yet.
    """
    if not server.is_ready:
        raise ValueError(f'{server.name} is not set up yet.')

    keys = generate_keypair()
    with transaction.atomic():
        device = Device.objects.create(
            server                = server,
            name                  = name,
            device_type           = device_type,
            traffic               = traffic,
            access_until          = access_until,
            user                  = user,
            public_key            = keys['public_key'],
            private_key_encrypted = encrypt(keys['private_key']),
            allocated_ip          = IPAllocator(server).allocate(),
        )
    return device, push([server])


def set_status(devices, status) -> list:
    """
    Enable, disable or revoke devices and update their servers.
    Returns errors. Revoked devices stay revoked.
    """
    if status != Device.Status.REVOKED:
        devices = [d for d in devices if d.status != Device.Status.REVOKED]
    ids = [d.pk for d in devices if d.status != status]
    Device.objects.filter(pk__in=ids).update(
        status=status, status_changed_at=timezone.now(), updated_at=timezone.now()
    )
    if status == Device.Status.REVOKED:
        DeviceInvite.objects.filter(
            device__in=ids, status=DeviceInvite.Status.PENDING
        ).update(status=DeviceInvite.Status.REVOKED)
    # Unchanged devices are pushed too, so repeating a failed action retries it
    return push(_by_server(devices))


def delete_devices(devices) -> None:
    """
    Remove access first and delete the records only once the server confirmed it.
    Raises WireGuardError and deletes nothing on a server that could not be updated.
    """
    for server, group in _by_server(devices).items():
        ids = [d.pk for d in group]
        # A device that is already off the server needs no connection
        if server.is_ready and any(d.has_access or d.on_server is not False for d in group):
            WireGuardManager(server).apply(exclude=ids)
        Device.objects.filter(pk__in=ids).delete()
    Device.objects.filter(pk__in=[d.pk for d in devices if not d.server_id]).delete()


def new_setup_link(device) -> DeviceInvite:
    """Create a fresh single-use setup link and cancel older ones."""
    device.invites.filter(status=DeviceInvite.Status.PENDING).update(status=DeviceInvite.Status.REVOKED)
    return DeviceInvite.objects.create(device=device)


def send_setup_link(device, base_url) -> DeviceInvite:
    from apps.invites.emails import send_device_invite

    invite = new_setup_link(device)
    send_device_invite(invite, base_url=base_url)
    return invite

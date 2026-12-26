import hashlib
import ipaddress
import logging
from datetime import datetime, timedelta, timezone as tz

from django.db import transaction

from . import access, commands
from .errors import CommandFailed, ConfigProblem
from .key_manager import decrypt, derive_public_key, encrypt
from .parser import ParsedPeer, parse_config, render_config
from .ssh_client import SSHSession

logger = logging.getLogger('wireguard')

KEEPALIVE = 25

BACKUPS_KEPT = 100


class WireGuardManager:
    """
    Every change to a WireGuard server goes through this class.

    The database says who should have access. apply() makes the server match
    and then reads the server back to confirm it. Peers the app does not know
    are never touched unless remove_unknown is set.
    """

    def __init__(self, server):
        self.server = server

    @property
    def interface(self):
        return self.server.interface_name

    def _devices(self):
        from apps.devices.models import Device
        return Device.objects.filter(server=self.server)\
            .select_related('allocated_ip', 'user__group').prefetch_related('user__group__rules')

    # Desired state

    def _adopt_server_details(self, devices, state):
        """
        Imported devices from older versions lost their preshared key and LAN
        routes in the database. Take them from the server before writing to it.
        """
        for device in devices:
            if device.extra_allowed_ips is not None:
                continue
            peer = state.peers.get(device.public_key)
            if peer is None:
                continue
            network   = commands.network_of(self.server.address)
            _, routes = peer.split_address(network)
            device.extra_allowed_ips = ', '.join(routes)
            if peer.preshared_key and not device.preshared_key_encrypted:
                device.preshared_key_encrypted = encrypt(peer.preshared_key)
            device.save(update_fields=['extra_allowed_ips', 'preshared_key_encrypted', 'updated_at'])

    def _peer_for(self, device, state) -> ParsedPeer:
        current   = state.peers.get(device.public_key)
        in_file   = next((p for p in state.config.peers if p.public_key == device.public_key), None)
        psk       = decrypt(device.preshared_key_encrypted) if device.preshared_key_encrypted else ''
        endpoint  = ''
        # Only keep an endpoint that the file already had. For a plain address
        # the live value is used, so a client that moved is not pushed back.
        if in_file and in_file.endpoint:
            host     = in_file.endpoint.rpartition(':')[0]
            is_ip    = host.startswith('[') or host.replace('.', '').isdigit()
            endpoint = (current.endpoint if is_ip and current else '') or in_file.endpoint
        return ParsedPeer(
            public_key    = device.public_key,
            preshared_key = psk,
            allowed_ips   = [f'{device.ip_address}/32', *device.extra_networks],
            endpoint      = endpoint,
            keepalive     = (current.keepalive if current else 0) or KEEPALIVE,
            name          = device.name,
        )

    def _routes(self, state, peers) -> set:
        """Networks outside the VPN subnet, which need their own route."""
        if state.config.get('table').lower() == 'off':
            return set()
        own = [
            ipaddress.ip_network(a.strip(), strict=False)
            for a in state.config.get('address').split(',') if a.strip()
        ]
        routes = set()
        for peer in peers:
            for item in peer.allowed_ips:
                net = ipaddress.ip_network(item, strict=False)
                if net.prefixlen == 0:
                    continue
                if not any(net.version == o.version and net.subnet_of(o) for o in own):
                    routes.add(str(net))
        return routes

    # Operations

    def apply(self, exclude=(), remove_unknown=False, start=False, retry=True) -> dict:
        """
        Make the peers on the server match the database without interrupting
        connected devices. Raises WireGuardError when it did not happen.
        `exclude` holds primary keys of devices that are about to be deleted.
        A failed change is tried again by the next checks. A failed deletion is
        not, because the device then stays in the app as it was.
        """
        from apps.server.models import ServerConfig

        try:
            with transaction.atomic():
                # The row lock stops two admins from overwriting each other
                self.server = ServerConfig.objects.select_for_update().get(pk=self.server.pk)
                with SSHSession(self.server) as ssh:
                    result = self._apply(ssh, exclude, remove_unknown, start)
        except Exception as e:
            self.server.health.mark_sync_failed(str(e), retry=retry and not exclude and not remove_unknown)
            raise
        self.server.health.mark_synced(result['unknown'])
        return result

    def _apply(self, ssh, exclude, remove_unknown, start) -> dict:
        state = commands.read_state(ssh, self.interface)
        self._require_usable(state)
        self._back_up(state)

        excluded = {str(pk) for pk in exclude}
        devices  = list(self._devices())
        self._adopt_server_details(devices, state)

        known   = {d.public_key for d in devices}
        allowed = [d for d in devices if d.has_access and str(d.pk) not in excluded]
        wanted  = [self._peer_for(d, state) for d in allowed]
        rules   = access.build(self.server, allowed)
        unknown = [] if remove_unknown else [p for k, p in state.peers.items() if k not in known]

        peers  = wanted + unknown
        before = self._routes(state, state.peers.values())
        after  = self._routes(state, peers)
        lines  = access.with_preup(state.config.interface_lines, self.interface, bool(rules))
        commands.sync_config(
            ssh, self.interface, render_config(lines, peers),
            add_routes=sorted(after), drop_routes=sorted(before - after), start=start,
            rules=rules, clean_rules=bool(state.rules) and not rules,
        )
        self._confirm(ssh, peers, rules, must_run=state.running or start)
        logger.info('Applied %d peers to %s', len(peers), self.server.name)
        return {
            'peers':   len(wanted),
            'removed': len([k for k in state.peers if k not in {p.public_key for p in peers}]),
            'unknown': [self._describe(p) for p in unknown],
            'running': state.running or start,
        }

    def _confirm(self, ssh, peers, rules, must_run, reason='app'):
        after    = commands.read_state(ssh, self.interface)
        expected = {p.public_key for p in peers}
        if must_run and not after.running:
            raise CommandFailed(f'WireGuard is not running on {self.server.name} after the update.')
        if set(after.peers) != expected:
            raise CommandFailed(
                f'{self.server.name} does not match after the update: '
                f'{len(expected - set(after.peers))} missing, {len(set(after.peers) - expected)} left over.'
            )
        if self._rules_differ(after, rules):
            raise CommandFailed(
                f'The group limits on {self.server.name} are not in place after the update. '
                'Another program on the server may be changing the firewall.'
            )
        self._back_up(after, reason)

    def _rules_differ(self, state, rules) -> bool:
        if not rules:
            return bool(state.rules)
        return state.rules != rules.digest or not access.has_preup(state.config, self.interface)

    # Backups

    def _back_up(self, state, reason='outside'):
        """Keep a copy of the config on the server when it differs from the newest one."""
        from apps.devices.models import Device
        from apps.server.models import ServerBackup

        if not state.raw or not state.config.get('privatekey'):
            return
        digest = hashlib.sha256(state.raw.encode()).hexdigest()
        newest = ServerBackup.objects.filter(server=self.server).values_list('digest', flat=True).first()
        if newest == digest:
            return
        ServerBackup.objects.create(
            server=self.server, digest=digest, content=encrypt(state.raw), peers=len(state.config.peers),
            reason=reason if newest else 'first',
            known_keys=list(Device.objects.filter(server=self.server).values_list('public_key', flat=True)),
        )
        old = ServerBackup.objects.filter(server=self.server).values_list('pk', flat=True)[BACKUPS_KEPT:]
        ServerBackup.objects.filter(pk__in=list(old)).delete()

    def restore_plan(self, backup, state=None) -> dict:
        """
        What restoring a backup does. Access of devices in the app always follows
        the app, so nobody who was blocked or deleted since gets back in.
        """
        config  = parse_config(decrypt(backup.content))
        devices = list(self._devices())
        current = {d.public_key for d in devices}
        deleted = set(backup.known_keys) - current
        others  = [p for p in config.peers if p.public_key not in current]
        return {
            'config':    config,
            'devices':   devices,
            'allowed':   [d for d in devices if d.has_access],
            'returning': [p for p in others if p.public_key not in deleted],
            'left_out':  [p for p in others if p.public_key in deleted],
            'new_key':   derive_public_key(config.get('privatekey')) != self.server.public_key,
        }

    def restore(self, backup) -> dict:
        """
        Put back the settings and the unmanaged peers of a backup and restart
        WireGuard. Also works on a new, empty Debian or Ubuntu VM.
        """
        from apps.server.models import ServerConfig

        from .provisioner import INSTALL_SCRIPT

        # Installing takes minutes, so it happens before anything in the database is locked
        with SSHSession(self.server) as ssh:
            if not commands.read_state(ssh, self.interface).has_config:
                ssh.run_script(INSTALL_SCRIPT, timeout=900)

        with transaction.atomic():
            self.server = ServerConfig.objects.select_for_update().get(pk=self.server.pk)
            plan   = self.restore_plan(backup)
            config = plan['config']
            self._read_interface(config, {})
            network = commands.network_of(self.server.address)
            outside = [d for d in plan['devices'] if ipaddress.ip_address(d.ip_address) not in network]
            if outside:
                raise ConfigProblem(
                    f'This backup uses the network {network}, but {outside[0].name} has the address '
                    f'{outside[0].ip_address}. Nothing was changed.'
                )
            with SSHSession(self.server) as ssh:
                state = commands.read_state(ssh, self.interface)
                self._back_up(state)
                peers = [self._peer_for(d, state) for d in plan['allowed']] + plan['returning']
                rules = access.build(self.server, plan['allowed'])
                lines = access.with_preup(config.interface_lines, self.interface, bool(rules))
                commands.restart_with_config(
                    ssh, self.interface, render_config(lines, peers), rules=rules,
                    clean_rules=bool(state.rules) and not rules,
                )
                if not state.has_config:
                    commands.start_at_boot(ssh, self.interface)
                self._confirm(ssh, peers, rules, must_run=True, reason='restored')
            self.server.save()
        self.server.health.mark_synced([self._describe(p) for p in plan['returning']], interface_drift=False)
        return plan

    def _require_usable(self, state):
        if not state.installed:
            raise ConfigProblem(f'WireGuard is not installed on {self.server.name}.')
        if not state.has_config:
            raise ConfigProblem(
                f'{commands.CONFIG_DIR}/{self.interface}.conf does not exist on {self.server.name}. '
                'Check the interface name.'
            )
        if not state.config.get('privatekey'):
            raise ConfigProblem(
                f'The config on {self.server.name} has no PrivateKey line, so the app will not change it.'
            )

    def apply_interface(self) -> None:
        """Write the interface settings from the database and restart WireGuard."""
        from apps.server.models import ServerConfig

        try:
            with transaction.atomic():
                self.server = ServerConfig.objects.select_for_update().get(pk=self.server.pk)
                with SSHSession(self.server) as ssh:
                    state = commands.read_state(ssh, self.interface)
                    self._require_usable(state)
                    self._adopt_keys(state)
                    devices = list(self._devices())
                    self._adopt_server_details(devices, state)
                    known   = {d.public_key for d in devices}
                    unknown = [p for k, p in state.peers.items() if k not in known]
                    allowed = [d for d in devices if d.has_access]
                    peers   = [self._peer_for(d, state) for d in allowed] + unknown
                    rules   = access.build(self.server, allowed)
                    lines   = access.with_preup(self.interface_lines(), self.interface, bool(rules))
                    self._back_up(state)
                    commands.restart_with_config(
                        ssh, self.interface, render_config(lines, peers), rules=rules,
                        clean_rules=bool(state.rules) and not rules,
                    )
                    self._confirm(ssh, peers, rules, must_run=True)
        except Exception as e:
            self.server.health.mark_sync_failed(str(e))
            raise
        self.server.health.mark_synced([self._describe(p) for p in unknown], interface_drift=False)

    def interface_lines(self) -> list:
        s = self.server
        lines = [f'Address = {s.address}', f'ListenPort = {s.listen_port}', f'MTU = {s.mtu}']
        lines += [f'PostUp = {line.strip()}' for line in s.post_up.splitlines() if line.strip()]
        lines += [f'PostDown = {line.strip()}' for line in s.post_down.splitlines() if line.strip()]
        lines.append(f'PrivateKey = {decrypt(s.private_key)}')
        return lines

    def _interface_differs(self, state) -> bool:
        s, config = self.server, state.config
        checks = [
            (config.get('address'), s.address),
            (config.get('listenport'), str(s.listen_port)),
            # A config without an MTU line runs with the WireGuard default
            (config.get('mtu') or '1420', str(s.mtu)),
        ]
        for key, value in (('postup', s.post_up), ('postdown', s.post_down)):
            checks.append((
                [v for v in config.interface.get(key, [])],
                [line.strip() for line in value.splitlines() if line.strip()],
            ))
        return any(a != b for a, b in checks)

    def read_settings(self) -> None:
        """Copy the interface settings from a running server to an unsaved one."""
        state = self.read()
        self._require_usable(state)
        self._read_interface(state.config, state.interface)

    def _read_interface(self, config, live) -> None:
        s         = self.server
        addresses = [a.strip() for a in config.get('address').split(',') if '.' in a]
        if not addresses:
            raise ConfigProblem(f'The config of {self.interface} on {s.ssh_host} has no IPv4 address.')
        interface     = ipaddress.IPv4Interface(addresses[0])
        s.address     = str(interface)
        s.server_ip   = str(interface.ip)
        s.vpn_subnet  = str(interface.network)
        s.listen_port = int(config.get('listenport') or live.get('listen_port') or 51820)
        s.mtu         = int(config.get('mtu') or 1420)
        s.post_up     = '\n'.join(config.interface.get('postup', []))
        s.post_down   = '\n'.join(config.interface.get('postdown', []))
        s.private_key = encrypt(config.get('privatekey'))
        s.public_key  = derive_public_key(config.get('privatekey'))

    def _adopt_keys(self, state):
        """Fill in server keys that were not entered when the server was added."""
        private = state.config.get('privatekey')
        changed = []
        if private and not self.server.private_key:
            self.server.private_key = encrypt(private)
            changed.append('private_key')
        if state.interface.get('public_key') and not self.server.public_key:
            self.server.public_key = state.interface['public_key']
            changed.append('public_key')
        if changed:
            self.server.save(update_fields=changed)

    def start(self) -> None:
        with SSHSession(self.server) as ssh:
            commands.start_interface(ssh, self.interface)

    def read(self, probe=False):
        with SSHSession(self.server) as ssh:
            return commands.read_state(ssh, self.interface, probe=probe)

    def remove_all_peers(self) -> int:
        """Used when a server is deleted together with everyone's access."""
        state = self.read()
        ids   = [d.pk for d in self._devices()]
        self.apply(exclude=ids, remove_unknown=True)
        return len(state.peers)

    def refresh(self) -> dict:
        """Read the server once and store everything the pages need."""
        from apps.devices.models import Device

        state = self.read(probe=True)
        if state.has_config:
            self._adopt_keys(state)
            self._back_up(state)

        with transaction.atomic():
            is_newest = self._claim_reading(state)
            devices   = list(self._devices())
            missing = extra = online = 0
            ended   = []
            usage   = {}
            now     = datetime.now(tz.utc)
            for device in devices:
                peer = state.peers.get(device.public_key)
                if peer:
                    usage[device.pk] = self._new_traffic(device, peer)
                    self._read_peer(device, peer, now)
                device.on_server = peer is not None
                if device.has_access and not peer:
                    missing += 1
                if peer and not device.has_access:
                    extra += 1
                    if device.access_ended:
                        ended.append(device)
                online += bool(state.running and device.is_online)
            if is_newest:
                Device.objects.bulk_update(devices, [
                    'on_server', 'last_handshake', 'last_seen', 'is_quiet', 'bytes_received', 'bytes_sent', 'endpoint',
                ], batch_size=200)
                self._count_traffic(usage)

        known = {d.public_key for d in devices}
        rules = access.build(self.server, devices) if state.has_config else None
        return {
            'running':         state.running,
            'installed':       state.installed,
            'has_config':      state.has_config,
            'peers_online':    online,
            'pending_changes': missing + extra,
            'ended':           ended,
            'rules_differ':    state.has_config and self._rules_differ(state, rules),
            'unknown_peers':   [self._describe(p) for k, p in state.peers.items() if k not in known],
            'interface_drift': state.has_config and self._interface_differs(state),
            'devices':         len(devices),
        }

    def _claim_reading(self, state) -> bool:
        """
        False when a newer reading is stored already. Counters only make sense in
        order, and two checks can run at the same time. The update also locks the
        row until the counters are saved.
        """
        from django.db.models import Q

        from apps.server.models import ServerHealthStatus

        clock = datetime.fromtimestamp(state.clock, tz=tz.utc) if state.clock else datetime.now(tz.utc)
        # A clock that was set back must not block new readings for long
        return bool(ServerHealthStatus.objects.filter(
            Q(counters_at__isnull=True) | Q(counters_at__lt=clock) | Q(counters_at__gt=clock + timedelta(minutes=5)),
            pk=self.server.health.pk,
        ).update(counters_at=clock))

    @staticmethod
    def _read_peer(device, peer, now):
        from apps.devices.models import Device

        if peer.last_handshake:
            device.last_handshake = datetime.fromtimestamp(peer.last_handshake, tz=tz.utc)
            # New data since the last check means the device was talking just now. An old
            # handshake means the data is from some time before this check.
            is_recent = (now - device.last_handshake).total_seconds() < Device.ONLINE_SECONDS
            if is_recent and peer.bytes_received != device.bytes_received:
                device.last_seen = now
            quiet_for       = (now - device.last_contact).total_seconds()
            device.is_quiet = quiet_for >= Device.QUIET_SECONDS
        device.bytes_received = peer.bytes_received
        device.bytes_sent     = peer.bytes_sent
        device.endpoint       = peer.endpoint

    @staticmethod
    def _new_traffic(device, peer) -> tuple:
        """Data since the last check. WireGuard counts from zero again after a restart."""
        never_read = device.on_server is None or (
            device.imported and not device.last_handshake and not device.bytes_received
        )
        if never_read:
            return 0, 0
        restarted = (
            device.on_server is False or peer.bytes_received < device.bytes_received or peer.bytes_sent < device.bytes_sent
        )
        if restarted:
            return peer.bytes_received, peer.bytes_sent
        return peer.bytes_received - device.bytes_received, peer.bytes_sent - device.bytes_sent

    @staticmethod
    def _count_traffic(usage):
        from django.utils import timezone

        from apps.devices.models import DeviceUsage

        usage = {pk: amounts for pk, amounts in usage.items() if any(amounts)}
        if not usage:
            return
        day  = timezone.localdate()
        rows = {row.device_id: row for row in DeviceUsage.objects.filter(day=day, device__in=usage)}
        for pk, row in rows.items():
            row.received += usage[pk][0]
            row.sent     += usage[pk][1]
        DeviceUsage.objects.bulk_update(rows.values(), ['received', 'sent'], batch_size=200)
        DeviceUsage.objects.bulk_create([
            DeviceUsage(device_id=pk, day=day, received=received, sent=sent)
            for pk, (received, sent) in usage.items() if pk not in rows
        ])

    @staticmethod
    def _describe(peer) -> dict:
        return {
            'public_key':  peer.public_key,
            'name':        peer.name,
            'allowed_ips': ', '.join(peer.allowed_ips),
            'handshake':   peer.last_handshake,
        }

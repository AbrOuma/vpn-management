import ipaddress
from dataclasses import dataclass, field


@dataclass
class ParsedPeer:
    """One WireGuard peer, read from a config file or from the live interface."""
    public_key:     str  = ''
    preshared_key:  str  = ''
    allowed_ips:    list = field(default_factory=list)
    endpoint:       str  = ''
    keepalive:      int  = 0
    name:           str  = ''
    last_handshake: int  = 0
    bytes_received: int  = 0
    bytes_sent:     int  = 0

    def split_address(self, network) -> tuple:
        """
        Return (vpn_ip, other_networks). The VPN address is the first single
        host inside the server subnet. Everything else, such as a LAN behind a
        site-to-site peer, is returned as routes.
        """
        vpn_ip, routes = '', []
        for item in self.allowed_ips:
            try:
                net = ipaddress.ip_network(item, strict=False)
            except ValueError:
                continue
            is_host = net.num_addresses == 1
            if not vpn_ip and is_host and net.version == network.version and net.network_address in network:
                vpn_ip = str(net.network_address)
            else:
                routes.append(str(net))
        return vpn_ip, routes


@dataclass
class ParsedConfig:
    """A wg-quick config. Interface lines are kept as written."""
    interface_lines: list = field(default_factory=list)
    interface:       dict = field(default_factory=dict)
    peers:           list = field(default_factory=list)

    def get(self, key: str) -> str:
        return ', '.join(self.interface.get(key.lower(), []))


def _split_list(value: str) -> list:
    return [part.strip() for part in value.split(',') if part.strip()]


def _to_int(value: str) -> int:
    return int(value) if value.isdigit() else 0


def parse_config(content: str) -> ParsedConfig:
    config  = ParsedConfig()
    section = None
    peer    = None
    comment = ''

    for raw in content.splitlines():
        line   = raw.strip()
        header = line.lower()

        if header == '[interface]':
            section, peer, comment = 'interface', None, ''
            continue
        if header == '[peer]':
            section = 'peer'
            peer    = ParsedPeer(name=comment)
            config.peers.append(peer)
            comment = ''
            continue
        if not line:
            comment = ''
            continue
        if line.startswith('#'):
            comment = line.lstrip('# ').strip()
            # A comment right under [Peer] is also commonly used as its name
            if peer and not peer.public_key and not peer.name:
                peer.name = comment
            continue
        if '=' not in line:
            continue

        key, _, value = line.partition('=')
        key   = key.strip().lower()
        value = value.strip()

        if section == 'interface':
            config.interface_lines.append(line)
            config.interface.setdefault(key, []).append(value)
        elif section == 'peer':
            value = value.split('#')[0].strip()
            if key == 'publickey':
                peer.public_key = value
            elif key == 'presharedkey':
                peer.preshared_key = value
            elif key == 'allowedips':
                peer.allowed_ips += _split_list(value)
            elif key == 'endpoint':
                peer.endpoint = value
            elif key == 'persistentkeepalive':
                peer.keepalive = _to_int(value)

    config.peers = [p for p in config.peers if p.public_key]
    return config


def parse_dump(output: str) -> tuple:
    """
    Parse `wg show <interface> dump`.
    Returns (interface, peers) where peers is keyed by public key.
    """
    lines = [line for line in output.strip().splitlines() if line.strip()]
    if not lines:
        return {}, {}

    head      = (lines[0].split('\t') + ['', '', ''])[:3]
    interface = {
        'private_key': '' if head[0] == '(none)' else head[0],
        'public_key':  '' if head[1] == '(none)' else head[1],
        'listen_port': _to_int(head[2]),
    }
    peers = {}
    for line in lines[1:]:
        parts = line.split('\t')
        if len(parts) < 8:
            continue
        key, psk, endpoint, allowed, handshake, received, sent, keepalive = parts[:8]
        peers[key] = ParsedPeer(
            public_key     = key,
            preshared_key  = '' if psk == '(none)' else psk,
            endpoint       = '' if endpoint == '(none)' else endpoint,
            allowed_ips    = [] if allowed == '(none)' else _split_list(allowed),
            last_handshake = _to_int(handshake),
            bytes_received = _to_int(received),
            bytes_sent     = _to_int(sent),
            keepalive      = _to_int(keepalive),
        )
    return interface, peers


def render_peer(peer: ParsedPeer) -> str:
    lines = []
    name  = ' '.join(peer.name.split())
    if name:
        lines.append(f'# {name}')
    lines += ['[Peer]', f'PublicKey = {peer.public_key}']
    if peer.preshared_key:
        lines.append(f'PresharedKey = {peer.preshared_key}')
    if peer.allowed_ips:
        lines.append(f'AllowedIPs = {", ".join(peer.allowed_ips)}')
    if peer.endpoint:
        lines.append(f'Endpoint = {peer.endpoint}')
    if peer.keepalive:
        lines.append(f'PersistentKeepalive = {peer.keepalive}')
    return '\n'.join(lines) + '\n'


def render_config(interface_lines: list, peers: list) -> str:
    # SaveConfig makes wg-quick overwrite this file on shutdown, which would undo our changes
    kept = [line for line in interface_lines if line.partition('=')[0].strip().lower() != 'saveconfig']
    body = '[Interface]\n' + '\n'.join(kept) + '\n'
    return body + ''.join('\n' + render_peer(peer) for peer in peers)


def hide_secrets(content: str) -> str:
    """The config text for reading on a page, without private and preshared keys."""
    lines = []
    for line in content.splitlines():
        if line.partition('=')[0].strip().lower() in ('privatekey', 'presharedkey'):
            line = f'{line.partition("=")[0].rstrip()} = (hidden)'
        lines.append(line)
    return '\n'.join(lines)

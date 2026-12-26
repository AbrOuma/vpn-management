import base64
import ipaddress
from dataclasses import dataclass, field
from shlex import quote

from . import access
from .errors import CommandFailed
from .parser import ParsedConfig, parse_config, parse_dump
from .ssh_client import SSHSession

CONFIG_DIR = '/etc/wireguard'


@dataclass
class ServerState:
    """What is really on the server right now."""
    installed:  bool         = False
    has_config: bool         = False
    config:     ParsedConfig = field(default_factory=ParsedConfig)
    running:    bool         = False
    interface:  dict         = field(default_factory=dict)
    live_peers: dict         = field(default_factory=dict)
    raw:        str          = ''
    clock:      float        = 0      # Time on the server when the counters were read
    rules:      str          = ''     # Digest of the group rules in place, or 'some' when incomplete

    @property
    def peers(self) -> dict:
        """
        Live peers when the interface is up, otherwise the ones in the file.
        Names and fixed endpoints only exist in the file, so they are added back.
        """
        in_file = {p.public_key: p for p in self.config.peers}
        if not self.running:
            return in_file
        for key, peer in self.live_peers.items():
            if key in in_file:
                peer.name = in_file[key].name
        return self.live_peers


# WireGuard has no "disconnected" signal, so ask every device that was recently
# connected for a sign of life. Even one that ignores ping sends an empty packet
# back when data reaches it, and that shows in the received counter.
PROBE_SCRIPT = '''
for ip in $(wg show {0} dump 2>/dev/null | awk -v now="$(date +%s)" '
  NR > 1 && $5 > now - 200 {{ n = split($4, a, ","); for (i = 1; i <= n; i++) if (a[i] ~ /^[0-9.]+\\/32$/) {{ sub("/32", "", a[i]); print a[i]; break }} }}')
do
  (ping -c 3 -i 0.3 -W 1 "$ip" || echo > "/dev/udp/$ip/9") >/dev/null 2>&1 &
done
wait
'''


def read_state(ssh: SSHSession, interface: str, probe: bool = False) -> ServerState:
    name   = quote(interface)
    output = ssh.run_script((PROBE_SCRIPT.format(name) if probe else '') + f'''
command -v wg >/dev/null 2>&1 && echo yes || echo no
echo '@@config'
[ -f {CONFIG_DIR}/{name}.conf ] && echo '@@exists'
cat {CONFIG_DIR}/{name}.conf 2>/dev/null
echo
echo '@@dump'
date +%s.%N
wg show {name} dump 2>/dev/null
echo '@@rules'
{access.state_script(interface)}
echo '@@end'
''')
    if '@@end' not in output:
        raise CommandFailed(f'{ssh.server.name} returned an incomplete answer.')

    installed, _, rest = output.partition('@@config\n')
    config, _, dump    = rest.partition('\n@@dump\n')
    dump, _, rules     = dump.partition('@@end')[0].partition('@@rules\n')
    clock, _, dump     = dump.partition('\n')
    raw                = config.replace('@@exists\n', '', 1).strip()
    rules              = rules.split()
    interface_info, peers = parse_dump(dump)
    return ServerState(
        installed  = installed.strip().endswith('yes'),
        has_config = '@@exists' in config,
        config     = parse_config(raw),
        raw        = raw + '\n' if raw else '',
        clock      = float(clock or 0),
        rules      = rules[-1].removeprefix('wgm-') if rules else '',
        running    = bool(dump.strip()),
        interface  = interface_info,
        live_peers = peers,
    )


def _write_file(path: str, content: str) -> str:
    encoded = base64.b64encode(content.encode()).decode()
    return f"base64 -d > {path} <<'WGM_EOF'\n{encoded}\nWGM_EOF\n"


def _route_command(action: str, network: str, interface: str) -> str:
    family = '-6' if ':' in network else '-4'
    suffix = ' 2>/dev/null || true' if action == 'del' else ''
    return f'ip {family} route {action} {quote(network)} dev {quote(interface)}{suffix}'


def _access_steps(interface: str, rules, clean: bool) -> tuple:
    """
    Shell lines to run before and after the peers change. Limits come first, so
    a limited device is never connected without them.
    """
    if rules:
        path = quote(access.script_path(interface))
        return f'''
{_write_file('"$work"/access', rules.script)}
chmod 700 "$work"/access
"$work"/access
mv "$work"/access {path}
''', ''
    return '', access.remove_script(interface) if clean else ''


def sync_config(ssh: SSHSession, interface: str, content: str, add_routes=(), drop_routes=(), start=False,
                rules=None, clean_rules=False) -> None:
    """
    Install a new config without dropping existing connections. The running
    interface is updated first, so a rejected config never replaces the file.
    """
    name   = quote(interface)
    routes = [_route_command('replace', r, interface) for r in add_routes]
    routes += [_route_command('del', r, interface) for r in drop_routes]
    before, after = _access_steps(interface, rules, clean_rules)
    script = f'''
set -euo pipefail
umask 077
mkdir -p {CONFIG_DIR}
work=$(mktemp -d {CONFIG_DIR}/.wgm.XXXXXX)
trap 'rm -rf "$work"' EXIT
{_write_file(f'"$work"/{name}.conf', content)}
wg-quick strip "$work"/{name}.conf > "$work"/live
if [ -f {CONFIG_DIR}/{name}.conf ]; then cp -p {CONFIG_DIR}/{name}.conf {CONFIG_DIR}/{name}.conf.bak; fi
{before}
if wg show {name} >/dev/null 2>&1; then
  wg syncconf {name} "$work"/live
  mv "$work"/{name}.conf {CONFIG_DIR}/{name}.conf
  {chr(10).join('  ' + r for r in routes) or ':'}
else
  mv "$work"/{name}.conf {CONFIG_DIR}/{name}.conf
  {'wg-quick up ' + name if start else ':'}
fi
{after}
'''
    ssh.run_script(script)


def restart_with_config(ssh: SSHSession, interface: str, content: str, rules=None, clean_rules=False) -> None:
    """
    Replace the config and restart the interface. Everyone reconnects.
    The previous config is put back if the new one does not start.
    """
    name = quote(interface)
    path = f'{CONFIG_DIR}/{name}.conf'
    before, after = _access_steps(interface, rules, clean_rules)
    ssh.run_script(f'''
set -uo pipefail
umask 077
mkdir -p {CONFIG_DIR}
work=$(mktemp -d {CONFIG_DIR}/.wgm.XXXXXX) || exit 1
trap 'rm -rf "$work"' EXIT
{_write_file(f'"$work"/{name}.conf', content)}
wg-quick strip "$work"/{name}.conf > /dev/null || exit 1
{f'({before}) || exit 1' if before else ''}
had_config=no
if [ -f {path} ]; then cp -p {path} "$work"/previous || exit 1; had_config=yes; fi
if wg show {name} >/dev/null 2>&1; then wg-quick down {name} >/dev/null 2>&1 || true; fi
mv "$work"/{name}.conf {path} || exit 1
if ! wg-quick up {name} 2> "$work"/error; then
  tail -3 "$work"/error >&2
  wg-quick down {name} >/dev/null 2>&1 || true
  if [ "$had_config" = yes ]; then
    cp -p "$work"/previous {path}
    wg-quick up {name} >/dev/null 2>&1 && echo 'The previous settings were restored.' >&2
  fi
  exit 1
fi
if [ "$had_config" = yes ]; then cp -p "$work"/previous {path}.bak; fi
{after}
''')


def start_interface(ssh: SSHSession, interface: str) -> None:
    name = quote(interface)
    ssh.run_script(f'wg show {name} >/dev/null 2>&1 || wg-quick up {name}')


def start_at_boot(ssh: SSHSession, interface: str) -> None:
    ssh.run_script(f'systemctl enable wg-quick@{quote(interface)}')


def network_of(address: str):
    """'10.0.0.1/24' becomes the network 10.0.0.0/24."""
    return ipaddress.ip_network(address.split(',')[0].strip(), strict=False)

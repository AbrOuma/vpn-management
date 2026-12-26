"""
Group access rules, enforced by iptables on the WireGuard server.

A limited device may only open connections to the destinations of its group.
Everyone else is not affected, and a server without limited devices gets no
rules at all.

The rules live in their own chains. A small script on the server holds them and
runs as PreUp, so they are back before anyone can connect after a reboot.
"""
import hashlib
import ipaddress
from dataclasses import dataclass
from shlex import quote

# Never part of "the internet". 169.254.0.0/16 holds the metadata service of cloud VMs.
NOT_INTERNET = {
    4: ['0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16', '172.16.0.0/12', '192.168.0.0/16'],
    6: ['::1/128', 'fc00::/7', 'fe80::/10'],
}
COMMANDS = {4: 'iptables', 6: 'ip6tables'}


def script_path(interface: str) -> str:
    return f'/etc/wireguard/wgm-access-{interface}.sh'


def preup_line(interface: str) -> str:
    return f'PreUp = {script_path(interface)}'


def chain_name(interface: str) -> str:
    return f'WGM-{interface}'


def with_preup(lines: list, interface: str, wanted: bool) -> list:
    """Interface lines with our PreUp line added or removed. Other lines stay as they are."""
    ours = script_path(interface)
    kept = [
        line for line in lines
        if not (line.partition('=')[0].strip().lower() == 'preup' and line.partition('=')[2].strip() == ours)
    ]
    return kept + [preup_line(interface)] if wanted else kept


def has_preup(config, interface: str) -> bool:
    return script_path(interface) in config.interface.get('preup', [])


@dataclass
class AccessRules:
    interface: str
    digest:    str
    script:    str


def _allow(rule) -> list:
    line = f'-d {rule.network}'
    if rule.protocol == 'icmp':
        return [f'{line} -p {"icmpv6" if rule.network.version == 6 else "icmp"} -j RETURN']
    if rule.protocol == 'any':
        return [f'{line} -j RETURN']
    if not rule.ports:
        return [f'{line} -p {rule.protocol} -j RETURN']
    # iptables takes at most 15 ports in one rule, and a range counts twice
    result, batch, size = [], [], 0
    for part in [p.strip().replace('-', ':') for p in rule.ports.split(',') if p.strip()]:
        weight = 2 if ':' in part else 1
        if size + weight > 15:
            result.append(batch)
            batch, size = [], 0
        batch.append(part)
        size += weight
    result.append(batch)
    return [f'{line} -p {rule.protocol} -m multiport --dports {",".join(b)} -j RETURN' for b in result]


def _group_lines(server, group, version) -> list:
    lines = [line for rule in group.rules.all() if rule.network.version == version for line in _allow(rule)]
    if version == 4:
        # Ping to the VPN server always works, so people can tell "not allowed" from "not connected"
        lines.append(f'-d {server.server_ip}/32 -p icmp --icmp-type echo-request -j RETURN')
    for item in [d.strip() for d in server.dns_servers.split(',') if d.strip()]:
        address = ipaddress.ip_address(item)
        if address.version == version and address.is_private:
            lines += [f'-d {address} -p {p} --dport 53 -j RETURN' for p in ('udp', 'tcp')]
    refuse = f'-g {chain_name(server.interface_name)}-0'
    if group.internet:
        inside = NOT_INTERNET[version] + ([server.vpn_subnet] if version == 4 else [])
        lines += [f'-d {net} {refuse}' for net in inside]
        # LOCAL is the server itself, also on its public address
        lines.append('-m addrtype ! --dst-type LOCAL -j RETURN')
    lines.append(refuse)
    return lines


def _tables(server, limited, version) -> list:
    """Lines for iptables-restore, or [] when this IP version needs none."""
    chain   = chain_name(server.interface_name)
    sources = []
    for device in limited:
        networks = [f'{device.ip_address}/32', *device.extra_networks]
        for net in [ipaddress.ip_network(n, strict=False) for n in networks]:
            if net.version == version:
                sources.append((str(net), device.limited_group))
    if not sources:
        return []
    groups = {group.pk: group for _, group in sources}
    icmp   = 'icmpv6' if version == 6 else 'icmp'
    lines  = [f':{chain} - [0:0]'] + [f':{chain}-{pk} - [0:0]' for pk in [0, *sorted(groups)]]
    # Only answers pass freely. Checking every packet a device sends means that a
    # tighter rule also ends connections that are already open.
    lines += [
        f'-A {chain} -m conntrack --ctstate ESTABLISHED,RELATED --ctdir REPLY -j RETURN',
        f'-A {chain} -p {icmp} -m conntrack --ctstate RELATED -j RETURN',
    ]
    lines += [f'-A {chain} -s {net} -g {chain}-{group.pk}' for net, group in sorted(sources, key=lambda s: s[0])]
    # Chain 0 refuses. A reset makes programs fail at once instead of waiting for a timeout.
    lines += [
        f'-A {chain}-0 -p tcp -j REJECT --reject-with tcp-reset',
        f'-A {chain}-0 -j REJECT --reject-with {"icmp6-adm-prohibited" if version == 6 else "icmp-admin-prohibited"}',
    ]
    for pk in sorted(groups):
        lines += [f'-A {chain}-{pk} {line}' for line in _group_lines(server, groups[pk], version)]
    return lines


_HELPERS = r'''
in_place() {  # command chain
  $1 -w 30 -S "$2" | awk -v rule="-A $2 -i $IF -j $CHAIN" -v card=" -i $IF " '
    done { next }
    $0 == rule { found = 1; done = 1 }
    /-j ACCEPT/ && (index($0, card) || $0 !~ / -(i|o|s|d|p|m) /) { done = 1 }
    END { exit !found }'
}
drop_copies() {  # command chain keep
  $1 -w 30 -S "$2" | tail -n +2 | { grep -nxF -- "-A $2 -i $IF -j $CHAIN" || true; } | cut -d: -f1 | sort -rn |
  while read -r n; do if [ "$n" -gt "$3" ]; then $1 -w 30 -D "$2" "$n"; fi; done
}
clean() {  # command, then the group chains to keep
  cmd=$1; shift
  old=""
  for c in $($cmd -w 30 -S | sed -n "s/^-N //p" | grep -xE -- "$CHAIN_RE-[0-9]+" || true); do
    case " $* " in *" $c "*) ;; *) old="$old $c";; esac
  done
  # They can point at each other, so empty all of them before deleting any
  for c in $old; do $cmd -w 30 -F "$c"; done
  for c in $old; do $cmd -w 30 -X "$c"; done
}
remove_all() {  # command
  command -v $1 >/dev/null 2>&1 || return 0
  $1 -w 30 -S 2>/dev/null | grep -xF -- "-N $CHAIN" >/dev/null || return 0
  drop_copies $1 FORWARD 0; drop_copies $1 INPUT 0
  $1 -w 30 -F "$CHAIN"
  clean $1
  $1 -w 30 -X "$CHAIN"
}
'''


def _header(interface: str) -> str:
    chain = chain_name(interface)
    regex = ''.join(f'\\{c}' if c in '.+' else c for c in chain)
    return f'IF={quote(interface)}\nCHAIN={quote(chain)}\nCHAIN_RE={quote(regex)}\n{_HELPERS}'


def _install(version: int, lines: list, digest: str, interface: str) -> str:
    cmd   = COMMANDS[version]
    chain = chain_name(interface)
    keep  = ' '.join(line[1:].split()[0] for line in lines if line.startswith(f':{chain}-'))
    body  = [line for line in lines if line.startswith(':')]
    body += [f'-A {chain} -m comment --comment wgm-{digest}']
    body += [line for line in lines if not line.startswith(':')]
    rules = '\n'.join(body)
    return f'''
command -v {cmd} >/dev/null 2>&1 || {{ echo "Group limits need {cmd}. Install it on the server and try again." >&2; exit 1; }}
{cmd}-restore -w 30 --noflush <<'WGM_RULES'
*filter
{rules}
COMMIT
WGM_RULES
for c in FORWARD INPUT; do
  if ! in_place {cmd} $c; then {cmd} -w 30 -I $c 1 -i "$IF" -j "$CHAIN"; drop_copies {cmd} $c 1; fi
done
clean {cmd} {keep}
'''


def build(server, devices) -> AccessRules | None:
    """Rules for the devices that have access, or None when nobody is limited."""
    limited = [d for d in devices if d.has_access and d.limited_group]
    if not limited:
        return None
    interface = server.interface_name
    tables    = {version: _tables(server, limited, version) for version in (4, 6)}
    digest    = hashlib.sha256(repr(tables).encode()).hexdigest()[:16]
    parts     = [
        _install(v, lines, digest, interface) if lines else f'remove_all {COMMANDS[v]}\n'
        for v, lines in tables.items()
    ]
    script = (
        '#!/bin/bash\n# Written by WireGuard Manager. Changes made here are overwritten.\nset -euo pipefail\n'
        + _header(interface) + ''.join(parts)
    )
    return AccessRules(interface, digest, script)


def remove_script(interface: str) -> str:
    """Take all our rules away again. Safe to run when there are none."""
    return f'{_header(interface)}\nremove_all iptables\nremove_all ip6tables\nrm -f {quote(script_path(interface))}\n'


def state_script(interface: str) -> str:
    """Print the digest when the rules are complete and in place, and "some" when any part of them exists."""
    return f'''(
{_header(interface)}
[ -f {quote(script_path(interface))} ] && echo some
command -v iptables >/dev/null 2>&1 || exit 0
iptables -w 10 -S 2>/dev/null | grep -xF -- "-N $CHAIN" >/dev/null || exit 0
echo some
[ -x {quote(script_path(interface))} ] || exit 0
in_place iptables FORWARD && in_place iptables INPUT || exit 0
iptables -w 10 -S "$CHAIN" | grep -oE 'wgm-[0-9a-f]{{16}}' | head -1
)
'''

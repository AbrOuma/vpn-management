"""A WireGuard server in memory, so the tests need no network."""
from unittest import mock

from wireguard import commands
from wireguard.errors import CommandFailed, ServerUnreachable
from wireguard.key_manager import derive_public_key, generate_private_key
from wireguard.parser import parse_config, render_config

PRIVATE_KEY = generate_private_key()

INTERFACE = [
    'Address = 10.0.0.1/24', 'SaveConfig = true', 'ListenPort = 51820', f'PrivateKey = {PRIVATE_KEY}',
]


class FakeServer:
    def __init__(self, peers=()):
        self.content      = render_config([], []).replace('[Interface]\n', '[Interface]\n' + '\n'.join(INTERFACE)) \
                            + ''.join('\n' + p for p in peers)
        self.live         = self._parse(self.content)
        self.running      = True
        self.reachable    = True
        self.reject_write = False
        self.routes       = set()
        self.restarts     = 0
        self.writes       = 0
        self.rules        = None

    @staticmethod
    def _parse(content):
        return {p.public_key: p for p in parse_config(content).peers}

    # Replacements for wireguard.commands

    def read_state(self, ssh, interface, probe=False):
        return commands.ServerState(
            installed=True, has_config=True, config=parse_config(self.content), running=self.running,
            interface={'public_key': derive_public_key(PRIVATE_KEY), 'listen_port': 51820},
            live_peers=dict(self.live) if self.running else {}, raw=self.content,
            rules=self.rules.digest if self.rules else '',
        )

    def _set_rules(self, rules, clean_rules):
        self.rules = rules or (None if clean_rules else self.rules)

    def sync_config(self, ssh, interface, content, add_routes=(), drop_routes=(), start=False, rules=None, clean_rules=False):
        if self.reject_write:
            raise CommandFailed('No space left on device')
        self.writes += 1
        self._set_rules(rules, clean_rules)
        self.content = content
        self.running = self.running or start
        old, self.live = self.live, self._parse(content)
        for key, peer in self.live.items():
            if key in old:
                peer.last_handshake = old[key].last_handshake
        self.routes = (self.routes | set(add_routes)) - set(drop_routes)

    def restart_with_config(self, ssh, interface, content, rules=None, clean_rules=False):
        self.restarts += 1
        self._set_rules(rules, clean_rules)
        self.content = content
        self.live    = self._parse(content)
        self.running = True

    def start_interface(self, ssh, interface):
        self.running = True

    def session(self, server):
        fake = self

        class Session:
            def __enter__(self):
                if not fake.reachable:
                    raise ServerUnreachable(f'Could not reach {server.ssh_host}.')
                return self

            def __exit__(self, *exc):
                return False
        return Session()

    def patch(self):
        """A context manager that points the app at this server."""
        return mock.patch.multiple(
            'wireguard.commands', read_state=self.read_state, sync_config=self.sync_config,
            restart_with_config=self.restart_with_config, start_interface=self.start_interface,
            start_at_boot=lambda ssh, interface: None,
        ), mock.patch('wireguard.manager.SSHSession', self.session)

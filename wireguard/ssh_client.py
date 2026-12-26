import base64
import binascii
import hashlib
import io
import logging
import socket

import paramiko

from .errors import CommandFailed, ConfigProblem, HostKeyChanged, ServerUnreachable, SSHAuthFailed

logger = logging.getLogger('wireguard')

CONNECT_TIMEOUT = 10
COMMAND_TIMEOUT = 60
KEY_CLASSES     = (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey)


def load_private_key(content: str) -> paramiko.PKey:
    """Turn the text of an SSH private key file into a key object."""
    content = content.replace('\r\n', '\n').strip() + '\n'
    for key_class in KEY_CLASSES:
        try:
            return key_class.from_private_key(io.StringIO(content))
        except paramiko.PasswordRequiredException:
            raise ConfigProblem('This SSH key is protected by a passphrase. Use a key without one.')
        except (paramiko.SSHException, ValueError, IndexError, binascii.Error):
            continue
    raise ConfigProblem(
        'This file is not an SSH private key the app can read. '
        'Use an Ed25519, ECDSA or RSA key in OpenSSH or PEM format.'
    )


def fingerprint(host_key_line: str) -> str:
    """SHA256 fingerprint in the same form ssh-keygen prints."""
    if not host_key_line:
        return ''
    raw    = base64.b64decode(host_key_line.split()[1])
    digest = base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip('=')
    return f'SHA256:{digest}'


class RememberHostKey(paramiko.MissingHostKeyPolicy):
    """Record the server identity the first time we connect to it."""

    def __init__(self, server):
        self.server = server

    def missing_host_key(self, client, hostname, key):
        if self.server.ssh_host_key:
            raise HostKeyChanged(self.changed_message(self.server))
        self.server.ssh_host_key = f'{key.get_name()} {key.get_base64()}'
        if self.server.pk:
            type(self.server).objects.filter(pk=self.server.pk).update(
                ssh_host_key=self.server.ssh_host_key
            )

    @staticmethod
    def changed_message(server):
        return (
            f'{server.ssh_host} is presenting a different SSH identity than before. '
            'If you rebuilt this VM, choose "Trust new identity" on its Configuration tab. '
            'If you did not, someone may be intercepting the connection.'
        )


class SSHSession:
    """
    One SSH connection used for a whole operation.

        with SSHSession(server) as ssh:
            ssh.run('uptime')
    """

    def __init__(self, server):
        self.server = server
        self.client = None

    def __enter__(self):
        self.client = self._connect()
        return self

    def __exit__(self, *exc):
        if self.client:
            self.client.close()

    def _credentials(self) -> dict:
        from .key_manager import decrypt
        if self.server.ssh_key_encrypted:
            return {'pkey': load_private_key(decrypt(self.server.ssh_key_encrypted))}
        if self.server.ssh_key_path:
            return {'key_filename': self.server.ssh_key_path}
        raise ConfigProblem(f'No SSH key is stored for "{self.server.name}". Upload one in Edit server.')

    def _connect(self):
        server = self.server
        if not server.ssh_host:
            raise ConfigProblem(f'"{server.name}" has no SSH host yet.')

        credentials = self._credentials()
        port        = server.ssh_port or 22
        client      = paramiko.SSHClient()
        client.set_missing_host_key_policy(RememberHostKey(server))

        if server.ssh_host_key:
            host_name = server.ssh_host if port == 22 else f'[{server.ssh_host}]:{port}'
            kind, data = server.ssh_host_key.split()[:2]
            client.get_host_keys().add(
                host_name, kind, paramiko.PKey.from_type_string(kind, base64.b64decode(data))
            )

        try:
            client.connect(
                hostname       = server.ssh_host,
                port           = port,
                username       = server.ssh_user,
                timeout        = CONNECT_TIMEOUT,
                banner_timeout = CONNECT_TIMEOUT,
                auth_timeout   = CONNECT_TIMEOUT,
                look_for_keys  = False,
                allow_agent    = False,
                **credentials,
            )
        except paramiko.BadHostKeyException:
            client.close()
            raise HostKeyChanged(RememberHostKey.changed_message(server))
        except HostKeyChanged:
            client.close()
            raise
        except paramiko.AuthenticationException:
            client.close()
            raise SSHAuthFailed(
                f'{server.ssh_host} refused the SSH key for user "{server.ssh_user}". '
                'Check the user name and the key in Edit server.'
            )
        except FileNotFoundError:
            client.close()
            raise ConfigProblem(f'The SSH key file "{server.ssh_key_path}" was not found. Upload the key in Edit server.')
        except (paramiko.SSHException, socket.error, EOFError) as e:
            client.close()
            if isinstance(e, paramiko.SSHException):
                # The port answered, but what is behind it did not speak SSH to us
                raise ServerUnreachable(
                    f'{server.ssh_host} accepted the connection on port {port} but closed it before SSH started. '
                    'The IP address may belong to another machine now, a firewall may be in between, '
                    'or the SSH service on the server is refusing connections.'
                )
            detail = 'timed out' if isinstance(e, TimeoutError) else (str(e) or type(e).__name__)
            raise ServerUnreachable(f'Could not reach {server.ssh_host} on port {port} over SSH ({detail}).')
        return client

    def run(self, command: str, stdin: str = None, timeout: int = COMMAND_TIMEOUT, check: bool = True) -> str:
        """Run a command and return its output. Raises CommandFailed on a non-zero exit."""
        try:
            channel = self.client.get_transport().open_session(timeout=CONNECT_TIMEOUT)
            channel.settimeout(timeout)
            channel.exec_command(command)
            if stdin is not None:
                channel.sendall(stdin.encode())
            channel.shutdown_write()

            # stderr is drained after stdout, so scripts must keep stderr short
            out  = channel.makefile('rb').read().decode(errors='replace')
            err  = channel.makefile_stderr('rb').read().decode(errors='replace')
            code = channel.recv_exit_status()
        except (TimeoutError, socket.timeout):
            raise CommandFailed(f'{self.server.name} did not finish the command within {timeout} seconds.')
        except (paramiko.SSHException, EOFError, OSError) as e:
            raise ServerUnreachable(f'The SSH connection to {self.server.name} dropped ({e or type(e).__name__}).')

        if check and code != 0:
            raise CommandFailed(self._explain(err or out, code))
        return out

    def run_script(self, script: str, timeout: int = COMMAND_TIMEOUT) -> str:
        """
        Run a bash script as root. The script travels over stdin, so keys in it
        never show up in the server process list.
        """
        shell = 'bash -s' if self.server.ssh_user == 'root' else 'sudo -n bash -s'
        return self.run(shell, stdin=script, timeout=timeout)

    def _explain(self, text: str, code: int) -> str:
        text = text.strip()
        if 'a password is required' in text or 'is not in the sudoers' in text:
            return (
                f'SSH user "{self.server.ssh_user}" needs passwordless sudo on {self.server.name}. '
                'See "Server requirements" in the README.'
            )
        lines = [line for line in text.splitlines() if line.strip() and not line.startswith('[#]')]
        return f'{self.server.name}: {" ".join(lines[-3:]) or f"command failed with exit code {code}"}'


def run_command(command: str, server) -> tuple:
    """Run one command on its own connection."""
    with SSHSession(server) as ssh:
        return ssh.run(command).strip(), ''

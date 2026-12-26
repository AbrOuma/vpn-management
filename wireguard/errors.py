class WireGuardError(Exception):
    """Base error. The message is always safe and useful to show to an admin."""


class ServerUnreachable(WireGuardError):
    """The server did not answer over SSH."""


class SSHAuthFailed(WireGuardError):
    """The server refused the SSH user or key."""


class HostKeyChanged(WireGuardError):
    """The server identity is not the one recorded on first connection."""


class CommandFailed(WireGuardError):
    """A command ran on the server and returned an error."""


class ConfigProblem(WireGuardError):
    """The WireGuard config on the server or in the database cannot be used."""

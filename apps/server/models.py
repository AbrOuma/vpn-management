import ipaddress
from datetime import timedelta

from django.db import models
from django.utils import timezone


class Traffic(models.TextChoices):
    """What a device sends through the tunnel. The rest uses its normal connection."""
    VPN = 'vpn', 'Only traffic for the VPN network'
    ALL = 'all', 'All internet traffic'


class ServerConfig(models.Model):

    class ProvisioningStatus(models.TextChoices):
        MANUAL       = 'manual',       'Manually Configured'
        PROVISIONING = 'provisioning', 'Provisioning'
        PROVISIONED  = 'provisioned',  'Provisioned'
        FAILED       = 'failed',       'Failed'

    name           = models.CharField(
                        max_length=100,
                        default='Primary Server',
                        help_text='A friendly name e.g. GCP Primary'
                     )
    interface_name = models.CharField(max_length=15, default='wg0')
    public_ip      = models.GenericIPAddressField(
                        help_text='The address devices connect to',
                        blank=True,
                        null=True,
                     )
    listen_port    = models.PositiveIntegerField(default=51820)
    vpn_subnet     = models.CharField(max_length=20, default='10.0.0.0/24')
    server_ip      = models.GenericIPAddressField(default='10.0.0.1')
    address        = models.CharField(
                        max_length=20,
                        default='10.0.0.1/24',
                        help_text='Server VPN address with mask e.g. 10.0.0.1/24'
                     )
    public_key     = models.TextField(
                        help_text='WireGuard server public key',
                        blank=True,
                     )
    private_key    = models.TextField(
                        help_text='Encrypted WireGuard server private key',
                        blank=True
                     )
    traffic        = models.CharField(
                        max_length=5,
                        choices=Traffic.choices,
                        default=Traffic.VPN,
                        help_text='Default for devices on this server'
                     )
    routed_networks = models.CharField(
                        max_length=300,
                        blank=True,
                        help_text='Networks behind the VPN that devices reach through it'
                     )
    dns_servers    = models.CharField(max_length=100, default='1.1.1.1,8.8.8.8')
    mtu            = models.PositiveIntegerField(default=1420)
    post_up        = models.TextField(
                        default=(
                            'iptables -A FORWARD -i wg0 -j ACCEPT; '
                            'iptables -A FORWARD -o wg0 -j ACCEPT; '
                            'iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE'
                        )
                     )
    post_down      = models.TextField(
                        default=(
                            'iptables -D FORWARD -i wg0 -j ACCEPT; '
                            'iptables -D FORWARD -o wg0 -j ACCEPT; '
                            'iptables -t nat -D POSTROUTING -o eth0 -j MASQUERADE'
                        )
                     )
    ssh_host       = models.CharField(
                        max_length=255,
                        blank=True,
                        help_text='IP address or host name'
                     )
    ssh_port       = models.PositiveIntegerField(default=22)
    ssh_host_key   = models.TextField(
                        blank=True,
                        help_text='Server SSH identity, recorded on first connection'
                     )
    ssh_user       = models.CharField(max_length=100, default='root')
    ssh_key_path   = models.CharField(max_length=500, blank=True, default='')
    ssh_key_encrypted = models.TextField(
                        blank=True,
                        help_text='Encrypted SSH private key content'
                     )

    # Provisioning
    provisioning_status = models.CharField(
                            max_length=15,
                            choices=ProvisioningStatus.choices,
                            default=ProvisioningStatus.MANUAL,
                          )
    provisioning_log    = models.TextField(blank=True, default='')
    provisioning_updated_at = models.DateTimeField(null=True, blank=True)
    gcp_instance_name   = models.CharField(max_length=100, blank=True)
    gcp_zone            = models.CharField(max_length=50, blank=True)
    gcp_project_id      = models.CharField(max_length=100, blank=True)
    aws_instance_id     = models.CharField(max_length=100, blank=True)
    aws_region          = models.CharField(max_length=50, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Server Configuration'

    def __str__(self):
        return f'{self.name} ({self.public_ip})'

    @property
    def network(self):
        return ipaddress.ip_network(self.vpn_subnet, strict=False)

    @property
    def extra_routes(self) -> list:
        return [n.strip() for n in self.routed_networks.split(',') if n.strip()]

    @property
    def health(self):
        status, _ = ServerHealthStatus.objects.get_or_create(server=self)
        return status

    @property
    def is_ready(self):
        """False while a VM is still being set up or when setup failed."""
        return self.provisioning_status in (
            self.ProvisioningStatus.MANUAL, self.ProvisioningStatus.PROVISIONED
        )

    @property
    def ssh_fingerprint(self):
        from wireguard.ssh_client import fingerprint
        return fingerprint(self.ssh_host_key)

    @property
    def has_nat(self):
        """Devices need NAT on the server to reach the internet through it."""
        return 'masquerade' in self.post_up.lower() or 'snat' in self.post_up.lower()

    @property
    def cloud(self):
        if self.aws_instance_id:
            return 'AWS'
        return 'GCP' if self.gcp_instance_name else ''


class IPAllocation(models.Model):

    class Status(models.TextChoices):
        FREE     = 'free',     'Free'
        ASSIGNED = 'assigned', 'Assigned'
        RESERVED = 'reserved', 'Reserved'

    server     = models.ForeignKey(
                    ServerConfig,
                    on_delete=models.CASCADE,
                    related_name='ip_allocations'
                 )
    ip_address = models.GenericIPAddressField()
    status     = models.CharField(
                    max_length=10,
                    choices=Status.choices,
                    default=Status.FREE
                 )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('server', 'ip_address')
        ordering        = ['ip_address']

    def __str__(self):
        return f'{self.ip_address} ({self.get_status_display()})'


class ServerHealthStatus(models.Model):
    """
    The last thing we learned about a server. Pages read this instead of
    connecting over SSH while the visitor waits.
    """

    class Sync(models.TextChoices):
        UNKNOWN = 'unknown', 'Not checked'
        SYNCED  = 'synced',  'In sync'
        PENDING = 'pending', 'Changes pending'
        FAILED  = 'failed',  'Update failed'

    # Two failed checks in a row are needed before a server counts as down
    FAILURES_BEFORE_DOWN = 2

    server     = models.OneToOneField(ServerConfig, on_delete=models.CASCADE, related_name='health_status')
    is_up      = models.BooleanField(default=False)
    checked_at = models.DateTimeField(null=True, blank=True)
    alerted_at = models.DateTimeField(null=True, blank=True)

    reachable          = models.BooleanField(default=False)
    failures           = models.PositiveIntegerField(default=0)
    last_error         = models.TextField(blank=True)
    peers_online       = models.PositiveIntegerField(default=0)
    unknown_peers      = models.JSONField(default=list, blank=True)
    interface_drift    = models.BooleanField(default=False)
    sync_state         = models.CharField(max_length=10, choices=Sync.choices, default=Sync.UNKNOWN)
    sync_error         = models.TextField(blank=True)
    pending_changes    = models.PositiveIntegerField(default=0)
    synced_at          = models.DateTimeField(null=True, blank=True)
    refresh_started_at = models.DateTimeField(null=True, blank=True)

    # Set while a change made in the app has not reached the server
    retry_at           = models.DateTimeField(null=True, blank=True)
    retry_count        = models.PositiveIntegerField(default=0)
    # Clock of the server at the newest reading, so an older one cannot overwrite it
    counters_at        = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f'{self.server.name} - {"UP" if self.is_up else "DOWN"}'

    @property
    def state(self):
        """One word for the interface: up, stopped, unreachable or unchecked."""
        if not self.checked_at:
            return 'unchecked'
        if not self.reachable:
            return 'unreachable'
        # is_up waits for a second failed check before sending alerts, the page does not
        return 'stopped' if self.failures else 'up'

    def mark_synced(self, unknown_peers, interface_drift=None):
        fields = {
            'sync_state':      self.Sync.SYNCED,
            'sync_error':      '',
            'pending_changes': 0,
            'synced_at':       timezone.now(),
            'unknown_peers':   unknown_peers,
            'retry_at':        None,
            'retry_count':     0,
        }
        if interface_drift is not None:
            fields['interface_drift'] = interface_drift
        type(self).objects.filter(pk=self.pk).update(**fields)

    RETRY_FIRST = timedelta(seconds=15)
    RETRY_MAX   = timedelta(minutes=5)

    def mark_sync_failed(self, error, retry=False):
        fields = {'sync_state': self.Sync.FAILED, 'sync_error': error}
        if retry:
            count = type(self).objects.values_list('retry_count', flat=True).get(pk=self.pk)
            wait  = min(self.RETRY_FIRST * 2 ** min(count, 10), self.RETRY_MAX)
            fields.update(retry_at=timezone.now() + wait, retry_count=count + 1)
        type(self).objects.filter(pk=self.pk).update(**fields)


class ServerBackup(models.Model):
    """A copy of the WireGuard config of a server, stored each time it changes."""

    class Reason(models.TextChoices):
        FIRST    = 'first',    'First copy'
        APP      = 'app',      'Changed in the app'
        OUTSIDE  = 'outside',  'Changed on the server'
        RESTORED = 'restored', 'Restored'

    server     = models.ForeignKey(ServerConfig, on_delete=models.CASCADE, related_name='backups')
    created_at = models.DateTimeField(auto_now_add=True)
    reason     = models.CharField(max_length=10, choices=Reason.choices)
    content    = models.TextField(help_text='Encrypted, because it holds private keys')
    digest     = models.CharField(max_length=64)
    peers      = models.PositiveIntegerField(default=0)
    # Devices the app knew at that time. One that is missing now was deleted on purpose.
    known_keys = models.JSONField(default=list)

    class Meta:
        ordering = ['-pk']

    def __str__(self):
        return f'{self.server.name} {self.created_at:%Y-%m-%d %H:%M}'


class JobRun(models.Model):
    """When a background job last ran, so the app can warn when nothing runs it."""
    name   = models.CharField(max_length=50, unique=True)
    ran_at = models.DateTimeField()

    def __str__(self):
        return f'{self.name} {self.ran_at}'

import uuid

from django.db import models
from django.utils import timezone

from apps.server.models import Traffic


class Device(models.Model):
    """
    A single WireGuard peer - one device belonging to one user.
    Each device gets its own key pair and its own IP address.
    """

    class Status(models.TextChoices):
        ACTIVE   = 'active',   'Active'    # Working normally
        DISABLED = 'disabled', 'Disabled'  # Temporarily blocked
        REVOKED  = 'revoked',  'Revoked'   # Permanently blocked, keys invalid

    class DeviceType(models.TextChoices):
        LAPTOP  = 'laptop',  'Laptop'
        PHONE   = 'phone',   'Phone'
        TABLET  = 'tablet',  'Tablet'
        SERVER  = 'server',  'Server'
        OTHER   = 'other',   'Other'

    id          = models.UUIDField(
                    primary_key=True,
                    default=uuid.uuid4,
                    editable=False
                  )
    user        = models.ForeignKey(
                    'users.VPNUser',
                    on_delete=models.CASCADE,
                    related_name='devices',
                    null=True,
                    blank=True,
                    help_text='Leave blank for unassigned imported devices'
                  )
    server = models.ForeignKey(
        'server.ServerConfig',
        on_delete=models.CASCADE,
        related_name='devices',
        null=True,
        blank=True,
    )
    name        = models.CharField(
                    max_length=100,
                    help_text="e.g. John's iPhone"
                  )
    device_type = models.CharField(
                    max_length=10,
                    choices=DeviceType.choices,
                    default=DeviceType.OTHER
                  )

    # WireGuard keys
    # Public key is always stored as plain text
    # Private and preshared keys are encrypted before saving
    public_key              = models.TextField(unique=True)
    private_key_encrypted   = models.TextField(
                                blank=True,
                                help_text='AES encrypted private key'
                              )
    preshared_key_encrypted = models.TextField(
                                blank=True,
                                help_text='AES encrypted preshared key'
                              )

    # Networks behind this device, such as a site LAN. NULL means the device was
    # imported by an older version and the value must still be read from the server.
    extra_allowed_ips = models.TextField(
                            null=True,
                            blank=True,
                            default='',
                            help_text='Comma separated e.g. 192.168.50.0/24'
                        )

    # Each device gets one IP from the pool
    allocated_ip = models.OneToOneField(
                    'server.IPAllocation',
                    on_delete=models.RESTRICT,
                    related_name='device'
                   )

    status   = models.CharField(
                max_length=10,
                choices=Status.choices,
                default=Status.ACTIVE
               )

    traffic = models.CharField(
                    max_length=5,
                    choices=[('', 'Server default'), *Traffic.choices],
                    default='',
                    blank=True
                )

    status_changed_at = models.DateTimeField(default=timezone.now)

    # The last day with access. The owner can have an end date too, and the earlier one counts.
    access_until = models.DateField(null=True, blank=True)

    # These fields are updated each time the server is checked
    on_server      = models.BooleanField(null=True, blank=True)
    endpoint       = models.CharField(max_length=100, blank=True)
    last_handshake = models.DateTimeField(null=True, blank=True)
    last_seen      = models.DateTimeField(null=True, blank=True)
    is_quiet       = models.BooleanField(default=False)
    bytes_sent     = models.BigIntegerField(default=0)
    bytes_received = models.BigIntegerField(default=0)

    # Was this device imported from an existing wg0.conf file?
    imported   = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'Device'

    # WireGuard renews the handshake about every 2 minutes while connected
    ONLINE_SECONDS = 180
    # Each check also pings connected devices. No sign of life for this long means it is gone.
    QUIET_SECONDS  = 20

    def __str__(self):
        owner = self.user.full_name if self.user else 'Unassigned'
        return f'{self.name} ({owner}) - {self.ip_address}'

    @property
    def ip_address(self):
        """Shortcut to get the IP string directly."""
        return self.allocated_ip.ip_address

    @property
    def extra_networks(self) -> list:
        return [n.strip() for n in (self.extra_allowed_ips or '').split(',') if n.strip()]

    @property
    def effective_traffic(self):
        return Traffic(self.traffic or (self.server.traffic if self.server else Traffic.VPN))

    @property
    def sends_all_traffic(self):
        return self.effective_traffic == Traffic.ALL

    @property
    def owner_suspended(self):
        return bool(self.user and self.user.status != self.user.Status.ACTIVE)

    @property
    def last_day(self):
        dates = [self.access_until, self.user.access_until if self.user else None]
        return min((d for d in dates if d), default=None)

    @property
    def access_ended(self):
        return bool(self.last_day and timezone.localdate() > self.last_day)

    @property
    def limited_group(self):
        """The group whose rules the server enforces for this device, if any."""
        group = self.user.group if self.user else None
        return group if group and group.limited else None

    @property
    def has_access(self):
        """Whether this device should be on the WireGuard server at all."""
        return self.status == self.Status.ACTIVE and not self.owner_suspended and not self.access_ended

    @property
    def is_online(self):
        if not self.has_access or not self.last_handshake:
            return False
        age = (timezone.now() - self.last_handshake).total_seconds()
        return age < self.ONLINE_SECONDS and not self.is_quiet

    @property
    def last_contact(self):
        """The last time we know the device was connected. None when it never was."""
        return max(filter(None, [self.last_handshake, self.last_seen]), default=None)

    @property
    def display_status(self):
        """online, offline, never, ended, suspended, disabled or revoked."""
        if self.status != self.Status.ACTIVE:
            return self.status
        if self.owner_suspended:
            return 'suspended'
        if self.access_ended:
            return 'ended'
        if self.is_online:
            return 'online'
        return 'offline' if self.last_handshake else 'never'

    @property
    def sync_problem(self):
        """Set when the server does not match what the app says."""
        if self.on_server is None:
            return ''
        if self.has_access and not self.on_server:
            return 'Not on the server yet'
        if self.on_server and not self.has_access:
            return 'Still has access on the server'
        return ''

    @property
    def last_activity(self):
        """Used for idle expiry. A new or re-enabled device gets a full period."""
        return max(filter(None, [self.last_contact, self.status_changed_at, self.created_at]))

    @property
    def has_config(self):
        """Imported devices keep their private key on the device itself."""
        return bool(self.private_key_encrypted)


class DeviceUsage(models.Model):
    """Data one device moved on one day."""
    device   = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='usage')
    day      = models.DateField()
    received = models.BigIntegerField(default=0)
    sent     = models.BigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['device', 'day'], name='one_usage_row_per_day')]

    def __str__(self):
        return f'{self.device_id} on {self.day}'


class DeviceRequest(models.Model):
    """Someone asks for a device in the user portal, and an admin answers."""

    class Status(models.TextChoices):
        WAITING   = 'waiting',   'Waiting'
        APPROVED  = 'approved',  'Approved'
        DECLINED  = 'declined',  'Declined'
        CANCELLED = 'cancelled', 'Taken back'

    user        = models.ForeignKey('users.VPNUser', on_delete=models.CASCADE, related_name='device_requests')
    name        = models.CharField(max_length=100)
    device_type = models.CharField(max_length=10, choices=Device.DeviceType.choices, default=Device.DeviceType.LAPTOP)
    note        = models.CharField(max_length=200, blank=True)
    status      = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    answer      = models.CharField(max_length=200, blank=True)
    device      = models.ForeignKey(Device, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    decided_by  = models.ForeignKey('accounts.Account', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    decided_at  = models.DateTimeField(null=True, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} for {self.user.full_name}'

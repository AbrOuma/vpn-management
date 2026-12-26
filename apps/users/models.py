import ipaddress
import uuid

from django.db import models
from django.utils import timezone



class Group(models.Model):
    name       = models.CharField(max_length=100, unique=True)
    # Users in a limited group only reach the destinations in its rules
    limited    = models.BooleanField(default=False)
    internet   = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name



class GroupRule(models.Model):
    """One destination that a limited group may reach. Everything else is refused by the server."""

    class Protocol(models.TextChoices):
        ANY  = 'any',  'Any'
        TCP  = 'tcp',  'TCP'
        UDP  = 'udp',  'UDP'
        PING = 'icmp', 'Ping'

    group       = models.ForeignKey(Group, on_delete=models.CASCADE, related_name='rules')
    destination = models.CharField(max_length=43)
    protocol    = models.CharField(max_length=4, choices=Protocol.choices, default=Protocol.ANY)
    ports       = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ['pk']

    def __str__(self):
        ports = f' port {self.ports}' if self.ports else ''
        return f'{self.destination} {self.get_protocol_display()}{ports}'

    @property
    def network(self):
        return ipaddress.ip_network(self.destination)



class VPNUser(models.Model):
    """
    A person who owns one or more VPN devices.
    This is NOT a Django auth user.
    They never log into the dashboard, only into the self-service portal
    via a magic link sent to their email.
    """

    class Status(models.TextChoices):
        ACTIVE    = 'active',    'Active'
        SUSPENDED = 'suspended', 'Suspended'  # All their devices stop working
        DELETED   = 'deleted',   'Deleted'    # Soft delete, data kept

    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email      = models.EmailField(unique=True)
    full_name  = models.CharField(max_length=150)
    group = models.ForeignKey(
        Group,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='users'
    )
    notes      = models.TextField(blank=True)
    status     = models.CharField(
                    max_length=15,
                    choices=Status.choices,
                    default=Status.ACTIVE
                )
    access_until = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['full_name']
        verbose_name = 'VPN User'

    def __str__(self):
        return f'{self.full_name} <{self.email}>'

    @property
    def is_active(self):
        return self.status == self.Status.ACTIVE and not self.access_ended

    @property
    def access_ended(self):
        """The end date itself is the last day with access."""
        return bool(self.access_until and timezone.localdate() > self.access_until)

    @property
    def display_status(self):
        return 'ended' if self.status == self.Status.ACTIVE and self.access_ended else self.status


class MagicLinkToken(models.Model):
    """
    A one-time login token for the self-service portal.
    User enters their email, receives a link, clicks it, they are in.
    No password needed.
    """

    user       = models.ForeignKey(
                    VPNUser,
                    on_delete=models.CASCADE,
                    related_name='magic_tokens'
                )
    token      = models.CharField(max_length=128, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used       = models.BooleanField(default=False)
    used_at    = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Magic link for {self.user.email}'

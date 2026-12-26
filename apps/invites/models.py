from django.db import models
from django.utils import timezone
from datetime import timedelta
import secrets
import uuid


def default_expiry():
    """Invite links expire after 48 hours by default."""
    return timezone.now() + timedelta(hours=48)


def generate_token():
    """
    Generate a cryptographically secure random token.
    The random module must never be used for security tokens.
    """
    return secrets.token_urlsafe(48)


class DeviceInvite(models.Model):
    """
    An expiring, single-use link that delivers the WireGuard config to
    the person who owns the device.

    Opening the link shows a button. Pressing it marks the link as used and
    shows the config in that browser only. Mail scanners that open links
    therefore do not use them up.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'  # Sent, waiting for user
        USED    = 'used',    'Used'     # User downloaded the config
        EXPIRED = 'expired', 'Expired'  # Past expiry date
        REVOKED = 'revoked', 'Revoked'  # Admin cancelled it

    id         = models.UUIDField(
                    primary_key=True,
                    default=uuid.uuid4,
                    editable=False
                 )
    device     = models.ForeignKey(
                    'devices.Device',
                    on_delete=models.CASCADE,
                    related_name='invites'
                 )
    token      = models.CharField(
                    max_length=128,
                    unique=True,
                    default=generate_token
                 )
    status     = models.CharField(
                    max_length=10,
                    choices=Status.choices,
                    default=Status.PENDING
                 )
    expires_at = models.DateTimeField(default=default_expiry)
    created_at = models.DateTimeField(auto_now_add=True)

    # Recorded when the user redeems the invite
    used_at    = models.DateTimeField(null=True, blank=True)
    used_ip    = models.GenericIPAddressField(
                    null=True,
                    blank=True,
                    help_text='IP address that redeemed this invite'
                 )

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Invite for {self.device.name} [{self.status}]'

    @property
    def is_valid(self):
        """
        An invite is only valid if it is still pending
        AND has not expired yet.
        """
        return (
            self.status == self.Status.PENDING and
            self.expires_at > timezone.now()
        )

    @property
    def display_status(self):
        if self.status == self.Status.PENDING and not self.is_valid:
            return 'Expired'
        return self.get_status_display()

    def mark_used(self, ip_address=None) -> bool:
        """Returns False when someone else used the link a moment earlier."""
        return bool(DeviceInvite.objects.filter(pk=self.pk, status=self.Status.PENDING).update(
            status=self.Status.USED, used_at=timezone.now(), used_ip=ip_address
        ))

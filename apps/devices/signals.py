from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Device


@receiver(post_delete, sender=Device)
def release_address(sender, instance, **kwargs):
    """Return the address to the pool however the device was deleted."""
    from apps.server.models import IPAllocation
    IPAllocation.objects.filter(pk=instance.allocated_ip_id).update(status=IPAllocation.Status.FREE)

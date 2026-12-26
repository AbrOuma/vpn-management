import logging

from django.db import transaction

logger = logging.getLogger('wireguard')


class IPAllocator:
    """Hands out addresses from a server's VPN subnet."""

    def __init__(self, server):
        self.server = server

    def allocate(self):
        """Reserve the lowest free address. Raises ValueError when none are left."""
        from apps.server.models import IPAllocation

        with transaction.atomic():
            allocation = (
                IPAllocation.objects
                .select_for_update()
                .filter(server=self.server, status=IPAllocation.Status.FREE)
                .order_by('ip_address')
                .first()
            )
            if not allocation:
                raise ValueError(
                    f'{self.server.name} has no free addresses in {self.server.vpn_subnet}. '
                    'Delete unused devices or rebuild the address pool.'
                )
            allocation.status = IPAllocation.Status.ASSIGNED
            allocation.save(update_fields=['status', 'updated_at'])
            return allocation

    def populate_pool(self) -> int:
        """Add every address in the subnet that is not in the pool yet."""
        from apps.server.models import IPAllocation

        existing = set(
            IPAllocation.objects.filter(server=self.server).values_list('ip_address', flat=True)
        )
        existing.add(self.server.server_ip)
        new = [
            IPAllocation(server=self.server, ip_address=str(ip))
            for ip in self.server.network.hosts() if str(ip) not in existing
        ]
        IPAllocation.objects.bulk_create(new, batch_size=1000, ignore_conflicts=True)
        return len(new)

    def rebuild_pool(self) -> dict:
        """Match the pool to the current subnet. Addresses in use are kept."""
        from apps.server.models import IPAllocation

        with transaction.atomic():
            pool     = IPAllocation.objects.filter(server=self.server)
            unused   = pool.filter(device__isnull=True).exclude(status=IPAllocation.Status.RESERVED)
            before   = unused.count()
            unused.delete()
            added    = self.populate_pool()
        return {'removed': before, 'added': added}

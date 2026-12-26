from django.core.cache import cache
from django.test import TestCase

from apps.accounts.models import Account
from apps.devices.models import Device
from apps.devices.services import create_device
from apps.server.models import ServerConfig
from apps.users.models import VPNUser
from wireguard.ip_allocator import IPAllocator
from wireguard.key_manager import derive_public_key, encrypt

from .fake_server import PRIVATE_KEY, FakeServer


class AppTest(TestCase):
    """One server, one user with one connected device, and the three admin roles."""

    @classmethod
    def setUpTestData(cls):
        cls.super_admin = Account.objects.create_superuser('super@example.com', 'a long password 1', full_name='Super')
        cls.net_admin   = Account.objects.create_user('net@example.com', 'a long password 1', full_name='Net', is_staff=True)
        cls.read_only   = Account.objects.create_user(
            'read@example.com', 'a long password 1', full_name='Read', is_staff=True, role=Account.Role.READ_ONLY
        )

    def setUp(self):
        cache.clear()
        self.fake = FakeServer()
        for patch in self.fake.patch():
            patch.start()
            self.addCleanup(patch.stop)
        self.server = ServerConfig.objects.create(
            name='Hub', ssh_host='192.0.2.1', public_ip='192.0.2.1', post_up='', post_down='',
            ssh_key_encrypted=encrypt('SSH KEY TEXT'), public_key=derive_public_key(PRIVATE_KEY),
        )
        IPAllocator(self.server).populate_pool()
        self.person = VPNUser.objects.create(email='jane@example.com', full_name='Jane')
        self.device, errors = create_device('Laptop', 'laptop', self.server, self.person)
        self.assertEqual(errors, [])
        self.client.force_login(self.net_admin)

    def on_server(self, device=None):
        return (device or self.device).public_key in self.fake.live

    def reload(self):
        self.device = Device.objects.select_related('user', 'server', 'allocated_ip').get(pk=self.device.pk)
        return self.device

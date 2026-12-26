from types import SimpleNamespace
from unittest import mock

from google.api_core.exceptions import NotFound
from google.cloud import compute_v1

from apps.server.models import ServerConfig
from wireguard.errors import ServerUnreachable
from wireguard.provisioner import WireGuardProvisioner

from .base import AppTest


class GoogleCloud(AppTest):
    """Our side of the Google API. Request objects are real, the clients are not."""

    def setUp(self):
        super().setUp()
        self.instances, self.firewalls = mock.Mock(), mock.Mock()
        nic = SimpleNamespace(access_configs=[SimpleNamespace(nat_i_p='192.0.2.9')])
        self.instances.get.return_value = SimpleNamespace(network_interfaces=[nic])
        for patch in (
            mock.patch('google.oauth2.service_account.Credentials.from_service_account_info'),
            mock.patch.object(compute_v1, 'InstancesClient', return_value=self.instances),
            mock.patch.object(compute_v1, 'FirewallsClient', return_value=self.firewalls),
            mock.patch('wireguard.provisioner.time.sleep'),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.vm = ServerConfig.objects.create(name='Test VM', ssh_host='', listen_port=51820)
        self.provisioner = WireGuardProvisioner(self.vm)

    def create(self):
        self.provisioner.create_gcp_vm('proj', 'us-central1-a', 'e2-micro', '{}', 'wireguard')
        self.vm.refresh_from_db()

    def test_vm_request(self):
        self.create()
        vm       = self.instances.insert.call_args.kwargs['instance_resource']
        metadata = {item.key: item.value for item in vm.metadata.items}
        self.assertEqual(metadata['enable-oslogin'], 'FALSE')
        self.assertTrue(metadata['ssh-keys'].startswith('wireguard:ssh-rsa '))
        self.assertTrue(vm.disks[0].initialize_params.disk_type.endswith('/pd-standard'))
        self.assertEqual(list(vm.service_accounts), [])
        rule = self.firewalls.insert.call_args.kwargs['firewall_resource']
        self.assertEqual((rule.allowed[0].I_p_protocol, list(rule.allowed[0].ports)), ('udp', ['51820']))
        self.assertEqual(list(rule.target_tags), list(vm.tags.items))
        self.assertEqual(self.vm.ssh_host, '192.0.2.9')

    def test_failed_vm_can_still_be_found_and_destroyed(self):
        self.instances.insert.side_effect = RuntimeError('quota')
        with self.assertRaises(RuntimeError):
            self.create()
        self.vm.refresh_from_db()
        self.assertTrue(self.vm.gcp_instance_name)
        self.instances.delete.side_effect = NotFound('gone')
        self.provisioner.destroy_gcp_vm('proj', 'us-central1-a', self.vm.gcp_instance_name, '{}')
        self.firewalls.delete.assert_called_once()

    def test_firewall_rule_stays_while_another_vm_needs_it(self):
        self.create()
        ServerConfig.objects.create(name='Other', gcp_project_id='proj', gcp_instance_name='x', listen_port=51820)
        self.provisioner.destroy_gcp_vm('proj', 'us-central1-a', self.vm.gcp_instance_name, '{}')
        self.instances.delete.assert_called_once()
        self.firewalls.delete.assert_not_called()

    def test_ssh_timeout_says_why(self):
        self.fake.reachable = False
        with mock.patch('wireguard.provisioner.SSHSession', self.fake.session):
            with self.assertRaisesMessage(ServerUnreachable, 'Could not reach'):
                self.provisioner._wait_for_ssh(attempts=2)

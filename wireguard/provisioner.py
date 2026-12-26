import logging
import re
import threading
import time
from shlex import quote

from django.db import connection as db_connection

from . import commands
from .errors import ConfigProblem, ServerUnreachable, WireGuardError
from .key_manager import derive_public_key, encrypt, generate_private_key
from .manager import WireGuardManager
from .parser import render_config
from .ssh_client import SSHSession

logger = logging.getLogger('wireguard')

# A fresh VM often runs apt on its own at first boot, so wait for that lock
INSTALL_SCRIPT = '''
set -e
export DEBIAN_FRONTEND=noninteractive
if ! command -v wg-quick >/dev/null 2>&1 || ! command -v iptables >/dev/null 2>&1; then
  if ! command -v apt-get >/dev/null 2>&1; then
    echo "Automatic setup supports Debian and Ubuntu. Install WireGuard yourself, then connect it as a running server." >&2
    exit 1
  fi
  apt-get -o DPkg::Lock::Timeout=300 update -y >/dev/null
  apt-get -o DPkg::Lock::Timeout=300 install -y wireguard iptables iputils-ping >/dev/null
fi
echo "net.ipv4.ip_forward=1" > /etc/sysctl.d/99-wireguard-manager.conf
sysctl -q -w net.ipv4.ip_forward=1
'''


class WireGuardProvisioner:

    def __init__(self, server):
        self.server = server

    def _append_log(self, message):
        from django.db.models import Value
        from django.db.models.functions import Concat
        from django.utils import timezone

        from apps.server.models import ServerConfig
        entry = f'[{time.strftime("%H:%M:%S")}] {message}\n'
        ServerConfig.objects.filter(pk=self.server.pk).update(
            provisioning_log=Concat('provisioning_log', Value(entry)),
            provisioning_updated_at=timezone.now(),
        )

    def _save(self, **fields):
        from apps.server.models import ServerConfig
        ServerConfig.objects.filter(pk=self.server.pk).update(**fields)
        self.server.refresh_from_db()

    def _set_status(self, status):
        self._save(provisioning_status=status)

    def _wait_for_ssh(self, attempts=15):
        self._append_log('Waiting for the VM to accept SSH connections...')
        reason = ''
        for attempt in range(1, attempts + 1):
            time.sleep(10)
            try:
                with SSHSession(self.server) as ssh:
                    ssh.run('true')
                self._append_log('SSH is ready.')
                return
            except WireGuardError as e:
                reason = str(e)
                self._append_log(f'Not ready yet ({attempt}/{attempts})')
        raise ServerUnreachable(f'The VM did not accept SSH connections in time. {reason}')

    def _install_and_configure(self):
        from wireguard.ip_allocator import IPAllocator

        name = self.server.interface_name
        with SSHSession(self.server) as ssh:
            self._append_log('Step 1/5: Connected over SSH. Checking the server...')
            state = commands.read_state(ssh, name)
            if state.peers:
                raise ConfigProblem(
                    f'{name} already exists here with {len(state.peers)} peers. Setup would delete them. '
                    'Delete this entry and add it as "A server that already runs WireGuard" instead.'
                )

            self._append_log('Step 2/5: Installing WireGuard. This can take a few minutes...')
            ssh.run_script(INSTALL_SCRIPT, timeout=900)

            self._append_log('Step 3/5: Creating keys...')
            private_key = generate_private_key()
            nic = ssh.run("ip -4 route show default | awk '{print $5; exit}'").strip()
            if not re.fullmatch(r'[a-zA-Z0-9_.@-]+', nic):
                raise ConfigProblem('The server has no default network route.')
            rule = 'iptables {0} FORWARD -i {1} -j ACCEPT; iptables {0} FORWARD -o {1} -j ACCEPT; ' \
                   'iptables -t nat {0} POSTROUTING -o {2} -j MASQUERADE'
            # WireGuard adds up to 80 bytes to every packet, which must still fit the network card
            limit = int(ssh.run(f'cat /sys/class/net/{quote(nic)}/mtu').strip() or 1500) - 80
            if self.server.mtu > limit:
                self._append_log(f'MTU set to {limit}, the largest that fits this network.')
                self._save(mtu=max(limit, 1280))
            self._save(
                private_key = encrypt(private_key),
                public_key  = derive_public_key(private_key),
                post_up     = rule.format('-A', name, nic),
                post_down   = rule.format('-D', name, nic),
            )

            self._append_log(f'Step 4/5: Starting WireGuard on {name}, using network card {nic}...')
            lines = WireGuardManager(self.server).interface_lines()
            commands.restart_with_config(ssh, name, render_config(lines, []))
            commands.start_at_boot(ssh, name)
            if not commands.read_state(ssh, name).running:
                raise ConfigProblem('WireGuard was installed but did not start.')

        self._append_log('Step 5/5: Preparing the address pool...')
        IPAllocator(self.server).populate_pool()

    def _run(self, work):
        """Run one setup path and record how it ended."""
        from apps.server.services import refresh_server
        self._set_status('provisioning')
        try:
            work()
            self._set_status('provisioned')
            self._append_log('Done. The server is ready.')
            refresh_server(self.server)
        except Exception as e:
            logger.exception('Setup of server %s failed', self.server.pk)
            self._append_log(f'ERROR: {e}')
            self._set_status('failed')

    @staticmethod
    def _start(target, *args):
        def run():
            try:
                target(*args)
            finally:
                db_connection.close()
        threading.Thread(target=run, daemon=True).start()

    # Existing VM path

    def provision_existing_vm(self):
        self._run(self._install_and_configure)

    def start_provision_existing_vm(self):
        self._start(self.provision_existing_vm)

    # GCP VM path

    @staticmethod
    def generate_ssh_keypair():
        import paramiko
        import io
        key     = paramiko.RSAKey.generate(2048)
        buf     = io.StringIO()
        key.write_private_key(buf)
        private = buf.getvalue()
        public  = f'ssh-rsa {key.get_base64()}'
        return private, public

    def create_gcp_vm(self, project_id, zone, machine_type, sa_json_str, ssh_user):
        import json
        from google.cloud import compute_v1
        from google.oauth2 import service_account

        self._append_log('Generating SSH key pair...')
        private_key_str, public_key_str = self.generate_ssh_keypair()

        sa_info     = json.loads(sa_json_str)
        credentials = service_account.Credentials.from_service_account_info(
            sa_info,
            scopes=['https://www.googleapis.com/auth/cloud-platform']
        )
        client        = compute_v1.InstancesClient(credentials=credentials)
        instance_name = f'wireguard-{self.server.pk}-{int(time.time())}'

        disk                   = compute_v1.AttachedDisk()
        disk.auto_delete       = True
        disk.boot              = True
        init                   = compute_v1.AttachedDiskInitializeParams()
        init.source_image      = 'projects/debian-cloud/global/images/family/debian-12'
        init.disk_size_gb      = 20
        init.disk_type         = f'zones/{zone}/diskTypes/pd-standard'
        disk.initialize_params = init

        nic                = compute_v1.NetworkInterface()
        access             = compute_v1.AccessConfig()
        access.name        = 'External NAT'
        access.type_       = 'ONE_TO_ONE_NAT'
        nic.access_configs = [access]

        instance                    = compute_v1.Instance()
        instance.name               = instance_name
        instance.machine_type       = f'zones/{zone}/machineTypes/{machine_type}'
        instance.disks              = [disk]
        instance.network_interfaces = [nic]
        instance.tags               = compute_v1.Tags(items=['wireguard-manager'])
        instance.metadata           = compute_v1.Metadata(items=[
            compute_v1.Items(
                key='ssh-keys',
                value=f'{ssh_user}:{public_key_str} {ssh_user}'
            ),
            # Projects with OS Login turned on would ignore the key above
            compute_v1.Items(key='enable-oslogin', value='FALSE'),
        ])

        self._open_gcp_port(project_id, credentials, compute_v1)

        # Saved before the VM exists, so a failed setup can still be cleaned up from the app
        self._save(
            ssh_key_encrypted=encrypt(private_key_str), gcp_instance_name=instance_name,
            gcp_zone=zone, gcp_project_id=project_id,
        )
        self._append_log(f'Creating VM: {instance_name} in {zone}...')
        op = client.insert(project=project_id, zone=zone, instance_resource=instance)
        self._append_log('Waiting for VM creation (this may take 1-2 minutes)...')
        op.result(timeout=300)
        self._append_log('VM created.')

        info        = client.get(project=project_id, zone=zone, instance=instance_name)
        external_ip = info.network_interfaces[0].access_configs[0].nat_i_p
        self._save(public_ip=external_ip, ssh_host=external_ip)
        self._append_log(f'VM external IP: {external_ip}')

    def provision_gcp_vm(self, project_id, zone, machine_type, sa_json_str):
        def work():
            self.create_gcp_vm(project_id, zone, machine_type, sa_json_str, self.server.ssh_user)
            self._wait_for_ssh()
            self._install_and_configure()
        self._run(work)

    def destroy_gcp_vm(self, project_id, zone, instance_name, sa_json_str):
        import json
        from google.api_core.exceptions import NotFound
        from google.cloud import compute_v1
        from google.oauth2 import service_account

        sa_info     = json.loads(sa_json_str)
        credentials = service_account.Credentials.from_service_account_info(
            sa_info,
            scopes=['https://www.googleapis.com/auth/cloud-platform']
        )
        client = compute_v1.InstancesClient(credentials=credentials)
        # Google finishes the deletion on its own. Errors such as missing rights show up here.
        try:
            client.delete(project=project_id, zone=zone, instance=instance_name)
        except NotFound:
            logger.info('GCP VM %s was already gone.', instance_name)
        self._close_gcp_port(project_id, credentials, compute_v1)

    def _close_gcp_port(self, project_id, credentials, compute_v1):
        """Remove our firewall rule, unless another server here still uses it."""
        from apps.server.models import ServerConfig
        port = self.server.listen_port
        if ServerConfig.objects.filter(
            gcp_project_id=project_id, listen_port=port
        ).exclude(gcp_instance_name='').exclude(pk=self.server.pk).exists():
            return
        try:
            compute_v1.FirewallsClient(credentials=credentials).delete(
                project=project_id, firewall=f'wireguard-manager-udp-{port}'
            )
        except Exception as e:
            # Left behind, the rule is harmless: it only applies to VMs with our tag
            logger.warning('Firewall rule for UDP %s was not removed: %s', port, e)

    def start_provision_gcp_vm(self, project_id, zone, machine_type, sa_json_str):
        self._start(self.provision_gcp_vm, project_id, zone, machine_type, sa_json_str)

    def _open_gcp_port(self, project_id, credentials, compute_v1):
        """The default GCP network blocks UDP, so the VPN port needs a firewall rule."""
        port = self.server.listen_port
        rule = compute_v1.Firewall(
            name          = f'wireguard-manager-udp-{port}',
            direction     = 'INGRESS',
            source_ranges = ['0.0.0.0/0'],
            target_tags   = ['wireguard-manager'],
            allowed       = [compute_v1.Allowed(I_p_protocol='udp', ports=[str(port)])],
        )
        try:
            compute_v1.FirewallsClient(credentials=credentials).insert(
                project=project_id, firewall_resource=rule
            ).result(timeout=120)
            self._append_log(f'Firewall opened for UDP {port}.')
        except Exception as e:
            if 'already exists' in str(e):
                self._append_log(f'Firewall already allows UDP {port}.')
                return
            self._append_log(
                f'WARNING: could not open UDP {port} ({type(e).__name__}). Devices cannot connect until you '
                f'allow it in VPC network > Firewall for the tag "wireguard-manager".'
            )

    # AWS VM path

    def create_aws_vm(self, region, instance_type, aws_access_key, aws_secret_key):
        import boto3

        self._append_log('Generating SSH key pair...')
        private_key_str, public_key_str = self.generate_ssh_keypair()

        self._append_log(f'Connecting to AWS region {region}...')
        ec2 = boto3.client(
            'ec2',
            region_name=region,
            aws_access_key_id=aws_access_key,
            aws_secret_access_key=aws_secret_key,
        )

        sg_name = f'wireguard-{self.server.pk}-{int(time.time())}'
        self._append_log(f'Creating security group {sg_name}...')
        sg    = ec2.create_security_group(
            GroupName=sg_name,
            Description='VPN Manager auto-created security group',
        )
        sg_id = sg['GroupId']
        ec2.authorize_security_group_ingress(
            GroupId=sg_id,
            IpPermissions=[
                {
                    'IpProtocol': 'tcp',
                    'FromPort': 22,
                    'ToPort': 22,
                    'IpRanges': [{'CidrIp': '0.0.0.0/0'}],
                },
                {
                    'IpProtocol': 'udp',
                    'FromPort': self.server.listen_port,
                    'ToPort': self.server.listen_port,
                    'IpRanges': [{'CidrIp': '0.0.0.0/0'}],
                },
            ]
        )
        self._append_log('Security group created.')

        key_name = f'wireguard-key-{self.server.pk}-{int(time.time())}'
        ec2.import_key_pair(
            KeyName=key_name,
            PublicKeyMaterial=public_key_str.encode('utf-8'),
        )
        self._append_log('SSH key imported.')

        self._append_log('Finding latest Ubuntu 22.04 AMI...')
        images = ec2.describe_images(
            Filters=[
                {'Name': 'name', 'Values': ['ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-*']},
                {'Name': 'state', 'Values': ['available']},
            ],
            Owners=['099720109477'],
        )
        if not images['Images']:
            raise ConfigProblem(f'No Ubuntu 22.04 image was found in {region}.')
        ami_id = sorted(
            images['Images'],
            key=lambda x: x['CreationDate'],
            reverse=True
        )[0]['ImageId']
        self._append_log(f'Using AMI: {ami_id}')

        self._append_log(f'Launching EC2 instance ({instance_type})...')
        response = ec2.run_instances(
            ImageId=ami_id,
            InstanceType=instance_type,
            MinCount=1,
            MaxCount=1,
            KeyName=key_name,
            SecurityGroupIds=[sg_id],
            BlockDeviceMappings=[{
                'DeviceName': '/dev/sda1',
                'Ebs': {'VolumeSize': 20, 'DeleteOnTermination': True},
            }],
        )
        instance_id = response['Instances'][0]['InstanceId']
        # Saved right away, so a failed setup can still be cleaned up from the app
        self._save(ssh_key_encrypted=encrypt(private_key_str), aws_instance_id=instance_id, aws_region=region)
        self._append_log(f'Instance launched: {instance_id}. Waiting for it to start...')

        waiter = ec2.get_waiter('instance_running')
        waiter.wait(InstanceIds=[instance_id])
        self._append_log('Instance is running.')

        info        = ec2.describe_instances(InstanceIds=[instance_id])
        external_ip = info['Reservations'][0]['Instances'][0]['PublicIpAddress']
        self._save(public_ip=external_ip, ssh_host=external_ip)
        self._append_log(f'Instance public IP: {external_ip}')

    def provision_aws_vm(self, region, instance_type, aws_access_key, aws_secret_key):
        def work():
            self.create_aws_vm(region, instance_type, aws_access_key, aws_secret_key)
            self._wait_for_ssh()
            self._install_and_configure()
        self._run(work)

    def destroy_aws_vm(self, instance_id, region, aws_access_key, aws_secret_key):
        import boto3

        ec2 = boto3.client(
            'ec2',
            region_name=region,
            aws_access_key_id=aws_access_key,
            aws_secret_access_key=aws_secret_key,
        )
        # AWS finishes the shutdown on its own. Errors such as missing rights show up here.
        ec2.terminate_instances(InstanceIds=[instance_id])

    def start_provision_aws_vm(self, region, instance_type, aws_access_key, aws_secret_key):
        self._start(self.provision_aws_vm, region, instance_type, aws_access_key, aws_secret_key)

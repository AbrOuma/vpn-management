import ipaddress
import re

from django import forms
from django.core.validators import MaxValueValidator, MinValueValidator

from wireguard.errors import WireGuardError
from wireguard.key_manager import derive_public_key, encrypt
from wireguard.ssh_client import load_private_key

from .models import ServerConfig, Traffic

MAX_KEY_FILE = 32 * 1024


def clean_interface_name(value):
    if not re.fullmatch(r'[a-zA-Z0-9_=+.-]{1,15}', value):
        raise forms.ValidationError('Use up to 15 letters, digits, dots, dashes or underscores, e.g. wg0.')
    return value


def clean_vpn_address(value):
    """Validate the server address and return it as 10.0.0.1/24."""
    try:
        address = ipaddress.IPv4Interface(value.strip())
    except ValueError:
        raise forms.ValidationError('Enter an address with a mask, e.g. 10.0.0.1/24.')
    if not 16 <= address.network.prefixlen <= 30:
        raise forms.ValidationError('Use a mask between /16 and /30.')
    if address.ip in (address.network.network_address, address.network.broadcast_address):
        raise forms.ValidationError(f'{address.ip} cannot be used by a host. Try {address.network.network_address + 1}.')
    return str(address)


def clean_dns(value):
    servers = [part.strip() for part in value.split(',') if part.strip()]
    for item in servers:
        try:
            ipaddress.ip_address(item)
        except ValueError:
            raise forms.ValidationError(f'"{item}" is not an IP address.')
    return ','.join(servers)


def clean_networks(value):
    networks = []
    for part in [p.strip() for p in value.split(',') if p.strip()]:
        try:
            network = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise forms.ValidationError(f'"{part}" is not a network. Write it like 192.168.50.0/24.')
        if network.prefixlen == 0:
            raise forms.ValidationError('This is every address. Choose "All internet traffic" instead.')
        networks.append(str(network))
    return ', '.join(networks)


def clean_ssh_key(upload):
    """Return the key text, or raise when the file is not a usable SSH key."""
    if upload.size > MAX_KEY_FILE:
        raise forms.ValidationError('This file is too large to be an SSH key.')
    try:
        content = upload.read().decode()
        load_private_key(content)
    except UnicodeDecodeError:
        raise forms.ValidationError('This file is not a text SSH key. Export it in OpenSSH format.')
    except WireGuardError as e:
        raise forms.ValidationError(str(e))
    return content


PORT_VALIDATORS = [MinValueValidator(1), MaxValueValidator(65535)]
MTU_VALIDATORS  = [MinValueValidator(1280), MaxValueValidator(9000)]

TRAFFIC_HELP = 'The default for devices on this server. You can change it for each device.'
ROUTES_HELP  = 'Such as a plant or office network, e.g. 192.168.50.0/24. Devices need a new config after a change.'
ADDRESS_HELP = 'The address of the server inside the VPN. Its mask sets how many devices fit: /24 gives 253.'


class NetworkFieldsMixin(forms.Form):
    """The WireGuard settings shared by all the setup forms."""
    interface_name = forms.CharField(max_length=15, label='Interface name', initial='wg0')
    listen_port    = forms.IntegerField(label='UDP port', initial=51820, validators=PORT_VALIDATORS)
    address        = forms.CharField(max_length=20, label='VPN address', initial='10.0.0.1/24', help_text=ADDRESS_HELP)
    dns_servers    = forms.CharField(max_length=100, label='DNS servers', initial='1.1.1.1,8.8.8.8', help_text='Given to devices. Separate with commas.')
    traffic        = forms.ChoiceField(label='Traffic through the VPN', choices=Traffic.choices, initial=Traffic.VPN, help_text=TRAFFIC_HELP)
    mtu            = forms.IntegerField(label='MTU', initial=1420, validators=MTU_VALIDATORS)

    def clean_interface_name(self):
        return clean_interface_name(self.cleaned_data['interface_name'])

    def clean_address(self):
        return clean_vpn_address(self.cleaned_data['address'])

    def clean_dns_servers(self):
        return clean_dns(self.cleaned_data['dns_servers'])

    def network_settings(self) -> dict:
        data      = self.cleaned_data
        interface = ipaddress.IPv4Interface(data['address'])
        return {
            'interface_name': data['interface_name'],
            'listen_port':    data['listen_port'],
            'address':        data['address'],
            'server_ip':      str(interface.ip),
            'vpn_subnet':     str(interface.network),
            'dns_servers':    data['dns_servers'],
            'traffic':        data['traffic'],
            'mtu':            data['mtu'],
        }


class ServerConfigForm(forms.ModelForm):
    ssh_key_file = forms.FileField(required=False, label='SSH private key', help_text='Stored encrypted.')
    private_key_input = forms.CharField(
        required=False, label='WireGuard private key',
        widget=forms.PasswordInput(attrs={'autocomplete': 'off'}),
        help_text='Leave empty to read it from the server.',
    )

    class Meta:
        model  = ServerConfig
        fields = [
            'name', 'ssh_host', 'ssh_port', 'ssh_user', 'public_ip', 'interface_name', 'listen_port',
            'address', 'dns_servers', 'traffic', 'routed_networks', 'mtu', 'public_key', 'post_up', 'post_down',
        ]
        labels = {
            'name': 'Server name', 'ssh_host': 'SSH host', 'ssh_port': 'SSH port', 'ssh_user': 'SSH user',
            'public_ip': 'Public IP', 'interface_name': 'Interface name', 'listen_port': 'UDP port',
            'address': 'VPN address', 'dns_servers': 'DNS servers', 'mtu': 'MTU',
            'traffic': 'Traffic through the VPN', 'routed_networks': 'Other networks to reach through the VPN',
            'public_key': 'WireGuard public key', 'post_up': 'PostUp commands', 'post_down': 'PostDown commands',
        }
        widgets = {
            'public_key': forms.TextInput(attrs={'autocomplete': 'off'}),
            'post_up':    forms.Textarea(attrs={'rows': 3, 'spellcheck': 'false'}),
            'post_down':  forms.Textarea(attrs={'rows': 3, 'spellcheck': 'false'}),
        }
        help_texts = {
            'name':        'For example GCP Primary.',
            'ssh_host':    'IP address or host name.',
            'ssh_user':    'Needs passwordless sudo.',
            'public_ip':   'The address devices connect to. Leave empty to use the SSH host.',
            'address':     ADDRESS_HELP,
            'dns_servers': 'Given to devices. Separate with commas.',
            'traffic':     TRAFFIC_HELP,
            'routed_networks': ROUTES_HELP,
            'public_key':  'Leave empty to read it from the server.',
            'post_up':     'Run as root on the server when WireGuard starts.',
            'post_down':   'Run as root on the server when WireGuard stops.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.old_address  = self.instance.address if self.instance.pk else None
        self.old_ssh_host = (self.instance.ssh_host, self.instance.ssh_port)
        self.fields['ssh_host'].required = True
        self.fields['public_ip'].required = False
        for name in ('listen_port', 'ssh_port'):
            self.fields[name].validators += PORT_VALIDATORS
        self.fields['mtu'].validators += MTU_VALIDATORS
        self.fields['post_up'].required = self.fields['post_down'].required = False
        if self.instance.pk:
            self.fields['private_key_input'].help_text = 'Leave empty to keep the current key.'
            self.fields['ssh_key_file'].help_text = 'Leave empty to keep the current key.'
        else:
            self.fields['ssh_key_file'].required = True
            self.fields['ssh_user'].initial = ''

    def clean_interface_name(self):
        return clean_interface_name(self.cleaned_data['interface_name'])

    def clean_address(self):
        address = clean_vpn_address(self.cleaned_data['address'])
        if self.instance.pk and address != self.old_address:
            network = ipaddress.IPv4Interface(address).network
            outside = [
                d.ip_address for d in self.instance.devices.select_related('allocated_ip')
                if ipaddress.ip_address(d.ip_address) not in network
            ]
            if outside:
                raise forms.ValidationError(
                    f'{len(outside)} devices use addresses outside {network}, for example {outside[0]}. '
                    'Delete them first or choose a larger network.'
                )
            if str(ipaddress.IPv4Interface(address).ip) in {
                d.ip_address for d in self.instance.devices.select_related('allocated_ip')
            }:
                raise forms.ValidationError('A device already uses this address.')
        return address

    def clean_dns_servers(self):
        return clean_dns(self.cleaned_data['dns_servers'])

    def clean_routed_networks(self):
        return clean_networks(self.cleaned_data['routed_networks'])

    def clean_ssh_key_file(self):
        upload = self.cleaned_data.get('ssh_key_file')
        return clean_ssh_key(upload) if upload else ''

    def clean_private_key_input(self):
        value = self.cleaned_data['private_key_input'].strip()
        if value:
            try:
                derive_public_key(value)
            except ValueError:
                raise forms.ValidationError('This is not a WireGuard private key.')
        return value

    def save(self, commit=True):
        server  = super().save(commit=False)
        ssh_key = self.cleaned_data['ssh_key_file']
        private = self.cleaned_data['private_key_input']
        if ssh_key:
            server.ssh_key_encrypted = encrypt(ssh_key)
        if private:
            server.private_key = encrypt(private)
            server.public_key  = derive_public_key(private)
        if (server.ssh_host, server.ssh_port) != self.old_ssh_host:
            server.ssh_host_key = ''
        if not server.public_ip:
            try:
                server.public_ip = str(ipaddress.ip_address(server.ssh_host))
            except ValueError:
                server.public_ip = None
        if server.address != self.old_address:
            interface         = ipaddress.IPv4Interface(server.address)
            server.server_ip  = str(interface.ip)
            server.vpn_subnet = str(interface.network)
        if commit:
            server.save()
        return server


class ConnectServerForm(forms.ModelForm):
    """Only what the app cannot find out by itself. The rest is read from the server."""
    ssh_key_file = forms.FileField(label='SSH private key', help_text='Stored encrypted.')

    class Meta:
        model  = ServerConfig
        fields = ['name', 'ssh_host', 'ssh_port', 'ssh_user', 'interface_name', 'public_ip', 'dns_servers', 'traffic']
        labels = ServerConfigForm.Meta.labels
        help_texts = {
            **ServerConfigForm.Meta.help_texts,
            'interface_name': 'The config file name without .conf, usually wg0.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial.update(name='', ssh_user='')
        self.fields['ssh_host'].required   = True
        self.fields['ssh_port'].validators += PORT_VALIDATORS

    clean_interface_name = ServerConfigForm.clean_interface_name
    clean_dns_servers    = ServerConfigForm.clean_dns_servers

    def clean_ssh_key_file(self):
        return clean_ssh_key(self.cleaned_data['ssh_key_file'])

    def clean(self):
        """Connect and take the settings that are in use. Problems show up in the form."""
        from wireguard.manager import WireGuardManager

        super().clean()
        if self.errors:
            return self.cleaned_data
        if not self.cleaned_data['public_ip']:
            try:
                self.cleaned_data['public_ip'] = str(ipaddress.ip_address(self.cleaned_data['ssh_host']))
            except ValueError:
                pass
        server = self.instance
        for name, value in self.cleaned_data.items():
            if name != 'ssh_key_file':
                setattr(server, name, value)
        server.ssh_key_path      = ''
        server.ssh_key_encrypted = encrypt(self.cleaned_data['ssh_key_file'])
        try:
            WireGuardManager(server).read_settings()
            clean_vpn_address(server.address)
        except WireGuardError as e:
            self.add_error(None, str(e))
        except forms.ValidationError as e:
            self.add_error(None, f'The server uses the address {server.address}. {e.messages[0]}')
        return self.cleaned_data


class ProvisionExistingForm(NetworkFieldsMixin):
    name         = forms.CharField(max_length=100, label='Server name', help_text='For example GCP Primary.')
    ssh_host     = forms.GenericIPAddressField(label='VM IP address', help_text='The public IP of your VM.')
    ssh_port     = forms.IntegerField(label='SSH port', initial=22, validators=PORT_VALIDATORS)
    ssh_user     = forms.CharField(max_length=100, label='SSH user', help_text='Needs passwordless sudo.')
    ssh_key_file = forms.FileField(label='SSH private key', help_text='Stored encrypted.')

    field_order = ['name', 'ssh_host', 'ssh_port', 'ssh_user', 'ssh_key_file']

    def clean_ssh_key_file(self):
        return clean_ssh_key(self.cleaned_data['ssh_key_file'])


GCP_ZONES = [
    ('africa-south1-a',   'Johannesburg (africa-south1-a)'),
    ('us-central1-a',     'Iowa (us-central1-a)'),
    ('us-east1-b',        'South Carolina (us-east1-b)'),
    ('us-west1-a',        'Oregon (us-west1-a)'),
    ('europe-west1-b',    'Belgium (europe-west1-b)'),
    ('europe-west2-a',    'London (europe-west2-a)'),
    ('asia-east1-a',      'Taiwan (asia-east1-a)'),
    ('asia-southeast1-a', 'Singapore (asia-southeast1-a)'),
    ('me-central1-a',     'Doha (me-central1-a)'),
]

GCP_MACHINE_TYPES = [
    ('e2-micro',      'e2-micro (1 GB, free tier in some US regions)'),
    ('e2-small',      'e2-small (2 GB)'),
    ('e2-medium',     'e2-medium (4 GB)'),
    ('n1-standard-1', 'n1-standard-1 (3.75 GB)'),
]

AWS_REGIONS = [
    ('af-south-1',     'Cape Town (af-south-1)'),
    ('us-east-1',      'N. Virginia (us-east-1)'),
    ('us-east-2',      'Ohio (us-east-2)'),
    ('us-west-1',      'N. California (us-west-1)'),
    ('us-west-2',      'Oregon (us-west-2)'),
    ('eu-west-1',      'Ireland (eu-west-1)'),
    ('eu-west-2',      'London (eu-west-2)'),
    ('eu-central-1',   'Frankfurt (eu-central-1)'),
    ('ap-southeast-1', 'Singapore (ap-southeast-1)'),
    ('ap-southeast-2', 'Sydney (ap-southeast-2)'),
    ('ap-northeast-1', 'Tokyo (ap-northeast-1)'),
    ('me-south-1',     'Bahrain (me-south-1)'),
]

AWS_INSTANCE_TYPES = [
    ('t3.micro',  't3.micro (1 GB)'),
    ('t2.micro',  't2.micro (1 GB, older regions only)'),
    ('t3.small',  't3.small (2 GB)'),
    ('t3.medium', 't3.medium (4 GB)'),
]


def clean_linux_user(value):
    if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', value):
        raise forms.ValidationError('Use lowercase letters, digits, dashes or underscores.')
    return value


class ProvisionGCPForm(NetworkFieldsMixin):
    name                 = forms.CharField(max_length=100, label='Server name', help_text='For example GCP Johannesburg.')
    gcp_project_id       = forms.CharField(max_length=100, label='Project ID', help_text='Shown on the GCP console home page.')
    gcp_zone             = forms.ChoiceField(choices=GCP_ZONES, label='Zone')
    machine_type         = forms.ChoiceField(choices=GCP_MACHINE_TYPES, label='Machine type')
    service_account_json = forms.FileField(label='Service account key (JSON)', help_text='Used once to create the VM. Not stored.')
    ssh_user             = forms.CharField(max_length=32, label='SSH user', initial='wireguard', help_text='Created on the VM.')

    field_order = ['name', 'gcp_project_id', 'gcp_zone', 'machine_type', 'service_account_json', 'ssh_user']

    def clean_ssh_user(self):
        return clean_linux_user(self.cleaned_data['ssh_user'])

    def clean_service_account_json(self):
        return read_service_account(self.cleaned_data['service_account_json'])


class ProvisionAWSForm(NetworkFieldsMixin):
    name           = forms.CharField(max_length=100, label='Server name', help_text='For example AWS Cape Town.')
    aws_access_key = forms.CharField(max_length=100, label='Access key ID', widget=forms.TextInput(attrs={'autocomplete': 'off'}))
    aws_secret_key = forms.CharField(
        max_length=200, label='Secret access key',
        widget=forms.PasswordInput(attrs={'autocomplete': 'off'}), help_text='Used once to create the VM. Not stored.',
    )
    aws_region     = forms.ChoiceField(choices=AWS_REGIONS, label='Region')
    instance_type  = forms.ChoiceField(choices=AWS_INSTANCE_TYPES, label='Instance type')

    field_order = ['name', 'aws_access_key', 'aws_secret_key', 'aws_region', 'instance_type']


def read_service_account(upload) -> str:
    """Return the JSON text after checking it is a service account key."""
    import json
    try:
        content = upload.read().decode()
        info    = json.loads(content)
    except ValueError:
        raise forms.ValidationError('This file is not valid JSON.')
    if not isinstance(info, dict) or info.get('type') != 'service_account' or not info.get('private_key'):
        raise forms.ValidationError('This is not a service account key. Download one from IAM > Service Accounts > Keys.')
    return content

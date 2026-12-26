import ipaddress

from django import forms

from apps.server.models import ServerConfig, Traffic
from apps.users.forms import DATE_INPUT
from apps.users.models import VPNUser

from .models import Device, DeviceRequest

TRAFFIC_HELP = 'All internet traffic also hides the device behind the server address, but uses server data.'
UNTIL_HELP   = 'Access ends after this day. Leave empty for no end.'
READY = [ServerConfig.ProvisioningStatus.MANUAL, ServerConfig.ProvisioningStatus.PROVISIONED]


def traffic_choices(servers) -> list:
    """Say what the server default is, when it is the same for every server that can be chosen."""
    defaults = {server.traffic for server in servers}
    label    = 'Server default'
    if len(defaults) == 1:
        text  = Traffic(defaults.pop()).label
        label = f'{label}: {text[0].lower()}{text[1:]}'
    return [('', label), *Traffic.choices]


class DeviceForm(forms.Form):
    name = forms.CharField(
        max_length=100, label='Device name', widget=forms.TextInput(attrs={'placeholder': "John's iPhone"})
    )
    device_type = forms.ChoiceField(choices=Device.DeviceType.choices, label='Type')
    server = forms.ModelChoiceField(
        queryset=ServerConfig.objects.filter(provisioning_status__in=READY).order_by('name'), label='Server'
    )
    user = forms.ModelChoiceField(
        queryset=VPNUser.objects.filter(status=VPNUser.Status.ACTIVE), required=False, label='Owner',
        empty_label='Nobody yet', help_text='The person who uses this device.',
    )
    traffic = forms.ChoiceField(
        choices=Device._meta.get_field('traffic').choices, required=False, label='Traffic through the VPN',
        help_text=TRAFFIC_HELP,
    )
    access_until = forms.DateField(required=False, label='Last day with access', widget=DATE_INPUT, help_text=UNTIL_HELP)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['traffic'].choices = traffic_choices(self.fields['server'].queryset)


class DeviceEditForm(forms.ModelForm):
    """Keys and the VPN address never change. Create a new device for that."""

    class Meta:
        model  = Device
        fields = ['name', 'device_type', 'user', 'traffic', 'access_until', 'extra_allowed_ips']
        labels = {
            'name': 'Device name', 'device_type': 'Type', 'user': 'Owner',
            'extra_allowed_ips': 'Networks behind this device', 'traffic': 'Traffic through the VPN',
            'access_until': 'Last day with access',
        }
        help_texts = {
            'traffic': TRAFFIC_HELP, 'access_until': UNTIL_HELP,
            'extra_allowed_ips': 'Only for a site gateway. Separate networks with commas, e.g. 192.168.50.0/24.',
        }
        widgets = {'extra_allowed_ips': forms.TextInput(), 'access_until': DATE_INPUT}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['user'].empty_label = 'Nobody'
        self.fields['user'].queryset = VPNUser.objects.exclude(status=VPNUser.Status.DELETED)
        # The setting lives in the device's own config, which the app does not have for imported devices
        if not self.instance.has_config:
            del self.fields['traffic']
        elif self.instance.server:
            self.fields['traffic'].choices = traffic_choices([self.instance.server])
        # NULL means the server has not been read yet, so an empty box here would lose routes
        if self.instance.extra_allowed_ips is None:
            del self.fields['extra_allowed_ips']

    def clean_extra_allowed_ips(self):
        value, networks = self.cleaned_data.get('extra_allowed_ips') or '', []
        others = Device.objects.filter(server=self.instance.server).exclude(pk=self.instance.pk)
        for item in filter(None, (part.strip() for part in value.split(','))):
            try:
                network = ipaddress.ip_network(item, strict=False)
            except ValueError:
                raise forms.ValidationError(f'"{item}" is not a network. Write it like 192.168.50.0/24.')
            if network.prefixlen == 0:
                raise forms.ValidationError(f'{network} would send all server traffic to this device.')
            if network.version == 4 and network.overlaps(self.instance.server.network):
                raise forms.ValidationError(f'{network} overlaps the VPN network {self.instance.server.network}.')
            for other in others:
                if str(network) in other.extra_networks:
                    raise forms.ValidationError(f'{network} already belongs to {other.name}.')
            networks.append(str(network))
        return ', '.join(networks)


class DeviceRequestForm(forms.ModelForm):
    """What people fill in in the user portal."""

    class Meta:
        model   = DeviceRequest
        fields  = ['name', 'device_type', 'note']
        labels  = {'name': 'Device name', 'device_type': 'Type', 'note': 'Note for your administrator'}
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'Work laptop', 'autofocus': True}),
            'note': forms.TextInput(attrs={'placeholder': 'I replaced my old laptop'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A server is not something people carry around
        self.fields['device_type'].choices = [c for c in Device.DeviceType.choices if c[0] != 'server']

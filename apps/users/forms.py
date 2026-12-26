import ipaddress
import re

from django import forms

from .models import Group, GroupRule, VPNUser

DATE_INPUT = forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'})


class VPNUserForm(forms.ModelForm):
    class Meta:
        model   = VPNUser
        fields  = ['full_name', 'email', 'group', 'access_until', 'notes']
        labels  = {'full_name': 'Full name', 'access_until': 'Last day with access'}
        widgets = {'notes': forms.Textarea(attrs={'rows': 3}), 'access_until': DATE_INPUT}
        help_texts = {
            'email':        'Setup links and portal logins go here.',
            'group':        'A limited group decides what this person can reach.',
            'access_until': 'All their devices are cut off after this day. Leave empty for no end.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['group'].empty_label = 'None'

    def clean_email(self):
        email = self.cleaned_data['email'].lower()
        if VPNUser.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Another user already has this email.')
        return email


class GroupForm(forms.ModelForm):
    limited = forms.TypedChoiceField(
        label='Can reach', coerce=lambda v: v == 'True', widget=forms.RadioSelect,
        choices=[('False', 'Everything on the VPN'), ('True', 'Only the destinations below')],
    )
    internet = forms.BooleanField(required=False, label='The internet, for devices that send all their traffic through the VPN')

    class Meta:
        model  = Group
        fields = ['name', 'limited', 'internet']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.initial['limited'] = str(self.instance.limited)

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        if Group.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Another group already has this name.')
        return name


class GroupRuleForm(forms.ModelForm):
    class Meta:
        model   = GroupRule
        fields  = ['description', 'destination', 'protocol', 'ports']
        widgets = {
            'description': forms.TextInput(attrs={'placeholder': 'Compressor PLC'}),
            'destination': forms.TextInput(attrs={'placeholder': '192.168.50.10', 'list': 'destinations', 'autocomplete': 'off'}),
            'ports':       forms.TextInput(attrs={'placeholder': 'All'}),
        }

    def clean_destination(self):
        value = self.cleaned_data['destination'].strip()
        try:
            network = ipaddress.IPv4Network(value, strict=False)
        except ValueError:
            raise forms.ValidationError('Enter an address or network, e.g. 192.168.50.10 or 192.168.50.0/24.')
        if network.prefixlen == 0:
            raise forms.ValidationError('This is every address. Tick the internet option instead.')
        return str(network)

    def clean_ports(self):
        parts = [p.strip() for p in self.cleaned_data['ports'].split(',') if p.strip()]
        for part in parts:
            if not re.fullmatch(r'\d{1,5}(-\d{1,5})?', part):
                raise forms.ValidationError('Write ports like 502 or 102, 8000-8010.')
            first, _, last = part.partition('-')
            if not 1 <= int(first) <= int(last or first) <= 65535:
                raise forms.ValidationError(f'{part} is not a valid port.')
        return ', '.join(parts)

    def clean(self):
        data = super().clean()
        if data.get('ports') and data.get('protocol') not in ('tcp', 'udp'):
            self.add_error('protocol', 'Choose TCP or UDP to use ports.')
        return data


GroupRuleFormSet = forms.inlineformset_factory(
    Group, GroupRule, form=GroupRuleForm, extra=0, can_delete=True, max_num=100,
)

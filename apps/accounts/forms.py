from django import forms
from django.contrib.auth.password_validation import validate_password

from .branding import MAX_LOGO, image_type
from .models import Account, Branding


class LoginForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs={'autofocus': True, 'autocomplete': 'username'}))
    password = forms.CharField(
        strip=False, widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'})
    )


class CodeForm(forms.Form):
    code = forms.CharField(
        max_length=20, label='Code',
        widget=forms.TextInput(attrs={'autofocus': True, 'autocomplete': 'one-time-code', 'inputmode': 'text'}),
    )


class TurnOffForm(forms.Form):
    password = forms.CharField(strip=False, widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}))


class FirstAdminForm(forms.ModelForm):
    code     = forms.CharField(max_length=20, label='Setup code', widget=forms.TextInput(attrs={'autocomplete': 'off', 'autofocus': True}))
    password = forms.CharField(
        strip=False, help_text='At least 12 characters.', widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
    )

    class Meta:
        model  = Account
        fields = ['full_name', 'email']
        labels = {'full_name': 'Full name'}

    field_order = ['code', 'full_name', 'email', 'password']

    def clean_password(self):
        validate_password(self.cleaned_data['password'], self.instance)
        return self.cleaned_data['password']


class EmailForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs={'autofocus': True, 'autocomplete': 'username'}))


class NewPasswordForm(forms.Form):
    """Choose a password. The current one is asked for when somebody is signed in already."""
    current  = forms.CharField(
        strip=False, label='Current password', widget=forms.PasswordInput(attrs={'autocomplete': 'current-password'}),
    )
    password = forms.CharField(
        strip=False, label='New password', help_text='At least 12 characters.',
        widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
    )
    again    = forms.CharField(
        strip=False, label='New password again', widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}),
    )

    def __init__(self, *args, account, ask_current=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.account = account
        if not ask_current:
            del self.fields['current']

    def clean_password(self):
        validate_password(self.cleaned_data['password'], self.account)
        return self.cleaned_data['password']

    def clean(self):
        data = super().clean()
        if data.get('password') and data.get('again') and data['password'] != data['again']:
            self.add_error('again', 'The two passwords are different.')
        return data


class AdminForm(forms.ModelForm):
    class Meta:
        model  = Account
        fields = ['full_name', 'email', 'role']
        labels = {'full_name': 'Full name'}

    def __init__(self, *args, editor=None, **kwargs):
        super().__init__(*args, **kwargs)
        if editor and self.instance.pk == editor.pk:
            self.fields['role'].disabled  = True
            self.fields['role'].help_text = 'You cannot change your own role.'
        elif not self.instance.pk:
            # The safest choice first. More rights are one click away.
            self.initial['role'] = Account.Role.READ_ONLY

    def clean_email(self):
        email = self.cleaned_data['email'].lower()
        if Account.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Another admin already has this email.')
        return email

    def save(self, commit=True):
        account = super().save(commit=False)
        account.is_staff     = True
        account.is_superuser = account.role == Account.Role.SUPER_ADMIN
        if not account.pk:
            account.set_unusable_password()
        if commit:
            account.save()
        return account


class BrandingForm(forms.ModelForm):
    new_logo = forms.FileField(
        required=False, label='New logo', help_text='SVG, PNG, JPG or WebP, up to 300 KB. Leave empty to keep the current one.',
        widget=forms.FileInput(attrs={'accept': '.svg,.png,.jpg,.jpeg,.webp'}),
    )
    remove_logo = forms.TypedChoiceField(
        label='Current logo', coerce=lambda v: v == 'True', choices=[('False', 'Keep it'), ('True', 'Go back to the original logo')],
    )

    class Meta:
        model  = Branding
        fields = ['name']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.logo_type:
            del self.fields['remove_logo']

    def clean_new_logo(self):
        upload = self.cleaned_data['new_logo']
        if not upload:
            return None
        if upload.size > MAX_LOGO:
            raise forms.ValidationError(f'This file has {upload.size // 1024} KB. The limit is {MAX_LOGO // 1024} KB.')
        data = upload.read()
        kind = image_type(data)
        if not kind:
            raise forms.ValidationError('This is not an SVG, PNG, JPG or WebP image.')
        return data, kind

    def save(self, commit=True):
        brand = self.instance
        if self.cleaned_data['new_logo']:
            brand.logo, brand.logo_type = self.cleaned_data['new_logo']
        elif self.cleaned_data.get('remove_logo'):
            brand.logo, brand.logo_type = None, ''
        return super().save(commit)

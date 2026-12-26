import json

from django import template
from django.utils import timezone
from django.utils.html import format_html

register = template.Library()

STATUS_WORDS = {
    'online': 'Online', 'offline': 'Offline', 'never': 'Never connected', 'disabled': 'Disabled',
    'revoked': 'Revoked', 'suspended': 'Owner suspended', 'ended': 'Access ended', 'active': 'Active', 'inactive': 'Deactivated',
    'up': 'Running', 'stopped': 'Stopped', 'unreachable': 'Unreachable', 'unchecked': 'Not checked yet',
    'provisioning': 'Setting up', 'failed': 'Setup failed',
}

DEVICE_ICONS = {'laptop': 'laptop', 'phone': 'phone', 'tablet': 'tablet', 'server': 'hdd-network'}


@register.filter
def status_word(value):
    return STATUS_WORDS.get(value, value)


@register.simple_tag
def status(value):
    """A status mark that app.js keeps up to date when it has data-f."""
    return format_html('<span class="st st-{}" data-f="status">{}</span>', value, STATUS_WORDS.get(value, value))


@register.simple_tag
def server_state(server):
    value = server.health.state if server.is_ready else server.provisioning_status
    return format_html('<span class="st st-{}" data-f="state">{}</span>', value, STATUS_WORDS.get(value, value))


@register.filter
def device_icon(device):
    return DEVICE_ICONS.get(device.device_type, 'display')


@register.filter
def ago(value):
    """Short age such as "4 min ago". The same steps as ago() in app.js."""
    if not value:
        return 'Never'
    seconds = max(0, int((timezone.now() - value).total_seconds()))
    if seconds < 60:
        return f'{seconds} s ago'
    if seconds < 3600:
        return f'{seconds // 60} min ago'
    if seconds < 86400:
        return f'{seconds // 3600} h ago'
    days = seconds // 86400
    if days >= 7:
        # "42 days ago" makes people count. A date does not.
        local = timezone.localtime(value)
        year  = f' {local.year}' if local.year != timezone.localtime().year else ''
        return f'{local.day} {local:%b}{year}'
    return f'{days} day ago' if days == 1 else f'{days} days ago'


@register.simple_tag
def live_ago(value, name='handshake'):
    ts = int(value.timestamp()) if value else ''
    return format_html('<span data-f="{}" data-ts="{}">{}</span>', name, ts, ago(value))


@register.filter
def traffic(value):
    value = float(value or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1024 or unit == 'TB':
            return f'{value:.1f} {unit}' if unit != 'B' and value < 100 else f'{value:.0f} {unit}'
        value /= 1024


@register.filter
def traffic_short(value):
    """Axis labels, such as "2 GB"."""
    return traffic(value).replace('.0 ', ' ')


@register.filter
def to_json(value):
    return json.dumps(value)


@register.inclusion_tag('partials/field.html')
def field(bound):
    widget = bound.field.widget
    kind   = 'form-select' if getattr(widget, 'input_type', '') == 'select' else 'form-control'
    css    = kind + (' is-invalid' if bound.errors else '')
    return {'field': bound, 'control': bound.as_widget(attrs={'class': css}), 'wide': getattr(bound, 'wide', True)}

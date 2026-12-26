from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone

from .models import DeviceUsage

DAYS = 30


def _top_of_axis(value: int) -> int:
    """The next round number, such as 2 GB or 500 MB, so the axis reads well."""
    unit = 1
    while value / unit >= 1000:
        unit *= 1024
    for step in (1, 2, 4, 10, 20, 40, 100, 200, 400, 1000):
        if value <= step * unit:
            return step * unit
    return value


def usage_chart(devices) -> dict:
    """Data per day for the last 30 days, ready to draw. `devices` is a queryset or list."""
    today = timezone.localdate()
    first = today - timedelta(days=DAYS - 1)
    rows  = DeviceUsage.objects.filter(device__in=devices, day__gte=first)
    found = {
        row['day']: (row['received'], row['sent'])
        for row in rows.values('day').annotate(received=Sum('received'), sent=Sum('sent'))
    }
    top  = _top_of_axis(max((sum(v) for v in found.values()), default=0) or 1)
    days = []
    for offset in range(DAYS):
        day            = first + timedelta(days=offset)
        received, sent = found.get(day, (0, 0))
        days.append({
            'day': day, 'received': received, 'sent': sent, 'total': received + sent,
            'received_height': f'{received * 100 / top:.2f}', 'sent_height': f'{sent * 100 / top:.2f}',
            'label': (DAYS - 1 - offset) % 7 == 0,
        })
    return {
        'days':     days,
        'top':      top,
        'middle':   top // 2,
        'received': sum(d['received'] for d in days),
        'sent':     sum(d['sent'] for d in days),
        'any':      any(d['total'] for d in days),
    }


def usage_by_device(server) -> list:
    """Devices of a server that moved data in the last 30 days, most first."""
    first  = timezone.localdate() - timedelta(days=DAYS - 1)
    totals = {
        row['device']: row
        for row in DeviceUsage.objects.filter(device__server=server, day__gte=first)
        .values('device').annotate(received=Sum('received'), sent=Sum('sent'))
    }
    result = []
    for device in server.devices.select_related('user', 'allocated_ip').filter(pk__in=totals):
        row = totals[device.pk]
        result.append({
            'device': device, 'received': row['received'], 'sent': row['sent'], 'total': row['received'] + row['sent'],
        })
    return sorted(result, key=lambda r: r['total'], reverse=True)[:50]

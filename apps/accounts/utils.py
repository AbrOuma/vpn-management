from django.core.cache import cache

LOGIN_ATTEMPTS = 10
LOGIN_WINDOW   = 15 * 60


def log_action(request, action, target, detail=''):
    from .models import AuditLog
    AuditLog.objects.create(actor=request.user, action=action, target=target[:255], detail=detail)


def log_action_system(action, target, detail=''):
    from .models import AuditLog
    AuditLog.objects.create(actor=None, action=action, target=target[:255], detail=detail)


def client_ip(request):
    """The last address in X-Forwarded-For is the one our own proxy added."""
    import ipaddress
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[-1].strip()
    for value in (forwarded, request.META.get('REMOTE_ADDR', '')):
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            continue
    return None


def _attempt_key(request, email):
    import hashlib
    raw = f'{email.lower()}|{client_ip(request) if request else ""}'
    return 'login-' + hashlib.sha256(raw.encode()).hexdigest()


def login_blocked(request, email):
    return cache.get(_attempt_key(request, email), 0) >= LOGIN_ATTEMPTS


def record_failed_login(request, email):
    key = _attempt_key(request, email)
    cache.add(key, 0, LOGIN_WINDOW)
    try:
        cache.incr(key)
    except ValueError:
        pass

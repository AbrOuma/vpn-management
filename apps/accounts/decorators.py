from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse


def _to_login(request):
    """Come back to the same page after signing in."""
    url = reverse('accounts:login')
    if request.method == 'GET':
        url += '?' + urlencode({'next': request.get_full_path()})
    return redirect(url)


def must_set_up_two_step(request) -> bool:
    return settings.REQUIRE_TWO_STEP and not request.user.totp_enabled


def staff_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _to_login(request)
        if not request.user.is_staff:
            return redirect('portal:login')
        if must_set_up_two_step(request) and not getattr(view_func, 'before_two_step', False):
            messages.warning(request, 'Everyone here needs two-step sign-in. Set it up to continue.')
            return redirect('accounts:two_step_setup')
        return view_func(request, *args, **kwargs)
    return wrapper


def write_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _to_login(request)
        if not request.user.can_write:
            messages.error(request, 'Your account is read-only, so nothing was changed.')
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapper


def superuser_required(view_func):
    @staff_required
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return _to_login(request)
        if not request.user.is_superuser:
            messages.error(request, 'Only a Super Admin can open that page.')
            return redirect('accounts:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapper


def before_two_step(view_func):
    """Mark a page that stays open while REQUIRE_TWO_STEP still waits for the setup."""
    view_func.before_two_step = True
    return view_func

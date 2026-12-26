import time
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout, update_session_auth_hash
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from rest_framework.authtoken.models import Token

from apps.devices.models import Device, DeviceRequest
from apps.invites.services import generate_qr_code
from apps.server.layout import fieldsets
from apps.server.models import ServerConfig
from apps.server.services import monitor_is_late, refresh_stale_servers, run_in_background
from apps.users.models import VPNUser
from wireguard.key_manager import decrypt, encrypt

from . import branding, first_admin, password_links, two_step
from .decorators import before_two_step, staff_required, superuser_required
from .email_errors import explain
from .forms import AdminForm, BrandingForm, CodeForm, EmailForm, FirstAdminForm, LoginForm, NewPasswordForm, TurnOffForm
from .models import Account, AuditLog, Branding
from .utils import log_action, log_action_system, login_blocked, record_failed_login

User = get_user_model()

# Between the password and the code
PENDING_KEY     = 'sign_in_pending'
PENDING_SECONDS = 5 * 60
NEW_SECRET_KEY  = 'two_step_secret'


def _after_login(request, user, target):
    return redirect(target or 'accounts:dashboard') if user.is_staff else redirect('portal:login')


def _find_account(email):
    """People do not always type capitals the way their address was entered."""
    return Account.objects.filter(email=email).first() or Account.objects.filter(email__iexact=email).first()


def login_view(request):
    if first_admin.is_needed():
        return redirect('accounts:first_admin')
    target = request.POST.get('next') or request.GET.get('next') or ''
    if not url_has_allowed_host_and_scheme(target, {request.get_host()}, require_https=request.is_secure()):
        target = ''
    if request.user.is_authenticated:
        return _after_login(request, request.user, target)

    form = LoginForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email']
        if login_blocked(request, email):
            form.add_error(None, 'Too many failed attempts. Wait 15 minutes and try again.')
        else:
            account = _find_account(email)
            user = authenticate(request, username=account.email if account else email, password=form.cleaned_data['password'])
            if user is not None:
                if user.totp_enabled:
                    request.session.cycle_key()
                    request.session[PENDING_KEY] = {'user': user.pk, 'at': int(time.time()), 'next': target}
                    return redirect('accounts:login_code')
                login(request, user)
                return _after_login(request, user, target)
            record_failed_login(request, email)
            form.add_error(None, 'The email or password is wrong.')
    return render(request, 'accounts/login.html', {'form': form, 'next': target})


def login_code(request):
    """The second step: a code from the authenticator app, or a recovery code."""
    pending = request.session.get(PENDING_KEY)
    account = Account.objects.filter(pk=pending['user'], is_active=True).first() if pending else None
    if not account or time.time() - pending['at'] > PENDING_SECONDS:
        request.session.pop(PENDING_KEY, None)
        return redirect('accounts:login')

    form = CodeForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        # Counted per account, so changing the address does not give more guesses
        limit = f'code|{account.pk}'
        if login_blocked(None, limit):
            form.add_error(None, 'Too many wrong codes. Wait 15 minutes and try again.')
        else:
            used = two_step.check_code(account, form.cleaned_data['code'])
            if used:
                request.session.pop(PENDING_KEY)
                account.refresh_from_db()
                login(request, account, backend='django.contrib.auth.backends.ModelBackend')
                if used == 'recovery':
                    log_action(request, 'Recovery Code Used', account.full_name)
                    messages.warning(request, f'You used a recovery code. {len(account.recovery_codes)} left.')
                return _after_login(request, account, pending['next'])
            record_failed_login(None, limit)
            form.add_error(None, 'This code is wrong or was already used. Wait for the next one and try again.')
    return render(request, 'accounts/login_code.html', {'form': form})


def first_admin_view(request):
    """Only works while there is no admin at all."""
    if not first_admin.is_needed():
        return redirect('accounts:login')
    form = FirstAdminForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        typed = form.cleaned_data['code'].strip().upper()
        if login_blocked(request, 'first-admin'):
            form.add_error(None, 'Too many wrong codes. Wait 15 minutes and try again.')
        elif not constant_time_compare(typed, first_admin.setup_code()):
            record_failed_login(request, 'first-admin')
            form.add_error('code', 'This is not the code shown where the app was started.')
        else:
            account = Account.objects.create_superuser(
                form.cleaned_data['email'], form.cleaned_data['password'], full_name=form.cleaned_data['full_name']
            )
            login(request, account)
            log_action(request, 'First Admin Created', account.full_name)
            messages.success(request, 'Your account is ready. Add your first server to begin.')
            return redirect('accounts:dashboard')
    return render(request, 'accounts/first_admin.html', {'form': form})


@require_POST
def logout_view(request):
    logout(request)
    return redirect('accounts:login')


# Passwords

def password_link(request, uid, token):
    """Opened from an invitation or a reset link."""
    account = password_links.account_for(uid, token)
    form    = NewPasswordForm(request.POST or None, account=account) if account else None
    if form and request.method == 'POST' and form.is_valid():
        invited = account.is_invited
        account.set_password(form.cleaned_data['password'])
        account.save(update_fields=['password'])
        log_action_system('Invitation Accepted' if invited else 'Password Reset', account.full_name, 'With a one-time link')
        # The link may be opened in a browser where someone else is signed in
        logout(request)
        messages.success(request, 'Password saved. Sign in with it now.')
        return redirect('accounts:login')
    response = render(request, 'accounts/password_link.html', {'form': form, 'account': account}, status=200 if account else 404)
    response.headers['Cache-Control'] = 'no-store'
    return response


def password_forgotten(request):
    form = EmailForm(request.POST or None)
    sent = False
    if settings.EMAIL_THROUGH and request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email']
        limit = f'forgotten|{email}'
        if login_blocked(request, limit):
            form.add_error(None, 'Too many requests. Wait 15 minutes and try again.')
        else:
            record_failed_login(request, limit)
            account = _find_account(email)
            if account and account.is_active and account.is_staff:
                # In the background, so the answer takes equally long for unknown addresses
                run_in_background(password_links.send, account, password_links.create(request, account))
            sent = True
    return render(request, 'accounts/password_forgotten.html', {'form': form, 'sent': sent, 'can_send': bool(settings.EMAIL_THROUGH)})


@staff_required
def password_change(request):
    form = NewPasswordForm(request.POST or None, account=request.user, ask_current=True)
    if request.method == 'POST' and form.is_valid():
        if login_blocked(request, request.user.email):
            form.add_error('current', 'Too many failed attempts. Wait 15 minutes and try again.')
        elif not request.user.check_password(form.cleaned_data['current']):
            record_failed_login(request, request.user.email)
            form.add_error('current', 'This is not your current password.')
        else:
            request.user.set_password(form.cleaned_data['password'])
            request.user.save(update_fields=['password'])
            update_session_auth_hash(request, request.user)
            log_action(request, 'Password Changed', request.user.full_name)
            messages.success(request, 'Password changed. Other browsers were signed out.')
            return redirect('accounts:settings')
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': 'Change password', 'back': reverse('accounts:settings'), 'submit': 'Change password',
        'working': 'Saving', 'intro': request.user.email, 'aside': 'Good to know',
        'checklist': ['You stay signed in here, and are signed out everywhere else', 'Your API token keeps working'],
        'sections': fieldsets(form, ('', '', ['current', 'password', 'again'])),
    })


@staff_required
def settings_view(request):
    user_tokens = None
    if request.user.is_superuser:
        user_tokens = Token.objects.select_related('user').exclude(user=request.user).order_by('user__email')
    return render(request, 'accounts/settings.html', {
        'token':       Token.objects.filter(user=request.user).first(),
        'user_tokens': user_tokens,
        'email_through': settings.EMAIL_THROUGH,
        'only_here':     not settings.PUBLIC_URL and request.get_host().split(':')[0] in ('localhost', '127.0.0.1'),
        'required':    settings.REQUIRE_TWO_STEP,
        'codes_left':  len(request.user.recovery_codes),
        'api_url':     request.build_absolute_uri('/api/v1/devices/'),
    })


# Two-step sign-in

@staff_required
@before_two_step
def two_step_setup(request):
    if request.user.totp_enabled:
        return redirect('accounts:settings')
    # Kept in the session until a code proves that the authenticator app has it
    stored = request.session.get(NEW_SECRET_KEY)
    secret = decrypt(stored) if stored else two_step.new_secret()
    if not stored:
        request.session[NEW_SECRET_KEY] = encrypt(secret)
    form = CodeForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        step = two_step.matching_step(secret, ''.join(form.cleaned_data['code'].split()))
        if step:
            codes = two_step.turn_on(request.user, secret, step)
            del request.session[NEW_SECRET_KEY]
            log_action(request, 'Two-Step Sign-In Turned On', request.user.full_name)
            return _show_codes(request, codes)
        form.add_error('code', 'This code does not match. Check that the time on your phone is set automatically.')
    response = render(request, 'accounts/two_step_setup.html', {
        'form': form, 'secret': ' '.join(secret[i:i + 4] for i in range(0, len(secret), 4)),
        'qr_code': generate_qr_code(two_step.setup_uri(request.user, secret)),
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


def _show_codes(request, codes):
    response = render(request, 'accounts/recovery_codes.html', {'codes': codes})
    response.headers['Cache-Control'] = 'no-store'
    return response


def _password_ok(request) -> bool:
    form = TurnOffForm(request.POST)
    if login_blocked(request, request.user.email):
        messages.error(request, 'Too many failed attempts. Wait 15 minutes and try again.')
    elif form.is_valid() and request.user.check_password(form.cleaned_data['password']):
        return True
    else:
        record_failed_login(request, request.user.email)
        messages.error(request, 'The password is wrong. Nothing was changed.')
    return False


@staff_required
@require_POST
def two_step_off(request):
    if _password_ok(request):
        two_step.turn_off(request.user)
        log_action(request, 'Two-Step Sign-In Turned Off', request.user.full_name)
        messages.success(request, 'Two-step sign-in is off.')
    return redirect('accounts:settings')


@staff_required
@require_POST
def recovery_codes_new(request):
    if not request.user.totp_enabled or not _password_ok(request):
        return redirect('accounts:settings')
    codes, request.user.recovery_codes = two_step.new_recovery_codes()
    request.user.save(update_fields=['recovery_codes'])
    log_action(request, 'Recovery Codes Replaced', request.user.full_name)
    return _show_codes(request, codes)


@superuser_required
@require_POST
def admin_reset_two_step(request, pk):
    account = get_object_or_404(Account, pk=pk)
    two_step.turn_off(account)
    log_action(request, 'Two-Step Sign-In Reset', account.full_name)
    messages.success(request, f'{account.full_name} can sign in with only the password now.')
    return redirect('accounts:admin_list')


@superuser_required
@require_POST
def email_test(request):
    try:
        send_mail(
            f'Test from {branding.app_name()}', 'Email works. Setup links and alerts will arrive like this one.',
            branding.sender(), [request.user.email],
        )
    except Exception as e:
        messages.error(request, f'The test email was not sent. {explain(e)}')
    else:
        messages.success(request, f'Test email sent to {request.user.email}.')
    return redirect('accounts:settings')


@superuser_required
def branding_view(request):
    """The name and logo people see."""
    brand = branding.current()
    form  = BrandingForm(request.POST or None, request.FILES or None, instance=brand)
    if request.method == 'POST' and form.is_valid():
        form.save()
        log_action(request, 'Name And Logo Changed', form.cleaned_data['name'])
        messages.success(request, 'Name and logo saved.')
        return redirect('accounts:settings')
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': 'Name and logo', 'back': reverse('accounts:settings'),
        'intro': 'What people see on every page, in emails and in their authenticator app.',
        'submit': 'Save', 'working': 'Saving', 'aside': 'About the logo',
        'checklist': [
            'It is shown on a dark ground on the sign-in page, so a light logo or one with its own background works best',
            'A square image fits best. It is also the icon in the browser tab',
        ],
        'sections': fieldsets(form, ('', '', ['name', 'new_logo', 'remove_logo'])),
    })


def logo(request):
    """The uploaded logo. Public, because the sign-in page shows it."""
    brand = Branding.objects.filter(pk=1).first()
    if not brand or not brand.logo_type:
        raise Http404
    return HttpResponse(bytes(brand.logo), content_type=brand.logo_type, headers={
        'Cache-Control': 'public, max-age=31536000',
        # An SVG can hold scripts. This keeps them off when someone opens the image on its own.
        'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        'X-Content-Type-Options': 'nosniff',
    })


@superuser_required
def activity(request):
    logs  = AuditLog.objects.select_related('actor')
    query = request.GET.get('q', '').strip()
    if query:
        logs = logs.filter(
            Q(action__icontains=query) | Q(target__icontains=query)
            | Q(detail__icontains=query) | Q(actor__full_name__icontains=query)
        )
    return render(request, 'accounts/activity.html', {
        'page': Paginator(logs, 50).get_page(request.GET.get('page')), 'query': query,
    })


@staff_required
@require_POST
def token_generate(request):
    Token.objects.filter(user=request.user).delete()
    Token.objects.create(user=request.user)
    log_action(request, 'API Token Generated', request.user.email)
    messages.success(request, 'New API token created. The old one stopped working.')
    return redirect('accounts:settings')


@staff_required
@require_POST
def token_revoke(request):
    Token.objects.filter(user=request.user).delete()
    log_action(request, 'API Token Revoked', request.user.email)
    messages.success(request, 'API token revoked.')
    return redirect('accounts:settings')


@staff_required
@require_POST
def admin_token_revoke(request, user_id):
    if not request.user.is_superuser:
        messages.error(request, 'Permission denied.')
        return redirect('accounts:settings')
    target_user = get_object_or_404(User, pk=user_id)
    Token.objects.filter(user=target_user).delete()
    log_action(request, 'API Token Revoked', target_user.email, f'Revoked by {request.user.full_name}')
    messages.success(request, f'Token revoked for {target_user.email}.')
    return redirect('accounts:settings')


@superuser_required
def admin_list(request):
    return render(request, 'accounts/admins.html', {'admins': Account.objects.filter(is_staff=True)})


ROLE_NOTES = [
    'Read Only can look, but cannot change anything or see keys', 'Network Admin manages servers, devices, users and groups',
    'Super Admin also manages admins and sees the activity log',
]


def _admin_form(form, title, intro, submit, checklist):
    return {
        'form': form, 'title': title, 'back': reverse('accounts:admin_list'), 'submit': submit, 'working': 'Saving',
        'intro': intro, 'aside': 'Roles', 'checklist': checklist,
        'sections': fieldsets(form, ('', '', ['full_name', 'email', 'role'])),
    }


def _give_link(request, account, invited_by=''):
    """Email a link to choose a password, and show it too, in case the email does not arrive."""
    link, problem = password_links.create(request, account), ''
    if settings.EMAIL_THROUGH:
        try:
            password_links.send(account, link, invited_by)
        except Exception as e:
            problem = explain(e)
    response = render(request, 'accounts/admin_link.html', {
        'account': account, 'link': link, 'problem': problem, 'emailed': bool(settings.EMAIL_THROUGH) and not problem,
    })
    response.headers['Cache-Control'] = 'no-store'
    return response


@superuser_required
def admin_add(request):
    form = AdminForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        account = form.save()
        log_action(request, 'Admin Invited', account.full_name, f'Role: {account.get_role_display()}')
        return _give_link(request, account, invited_by=request.user.full_name)
    return render(request, 'partials/form_page.html', _admin_form(
        form, 'Add admin', 'They get a link to choose their own password.', 'Add admin', ROLE_NOTES
        + ['Someone who only needs the VPN is a user, not an admin'],
    ))


@superuser_required
def admin_edit(request, pk):
    account = get_object_or_404(Account, pk=pk)
    form    = AdminForm(request.POST or None, instance=account, editor=request.user)
    if request.method == 'POST' and form.is_valid():
        account = form.save()
        log_action(request, 'Admin Updated', account.full_name, f'Role: {account.get_role_display()}')
        messages.success(request, f'{account.full_name} updated.')
        return redirect('accounts:admin_list')
    return render(request, 'partials/form_page.html', _admin_form(
        form, f'Edit {account.full_name}', account.email, 'Save changes', ROLE_NOTES,
    ))


@superuser_required
@require_POST
def admin_link(request, pk):
    account = get_object_or_404(Account, pk=pk, is_staff=True)
    if not account.is_active:
        messages.error(request, f'{account.full_name} is deactivated. Activate the account first.')
        return redirect('accounts:admin_list')
    invited = account.is_invited
    if invited:
        # Older invitations stop working
        account.set_unusable_password()
        account.save(update_fields=['password'])
    log_action(request, 'Invitation Sent Again' if invited else 'Password Link Created', account.full_name)
    return _give_link(request, account, invited_by=request.user.full_name if invited else '')


@superuser_required
@require_POST
def admin_deactivate(request, pk):
    account = get_object_or_404(Account, pk=pk)
    if account.pk == request.user.pk:
        messages.error(request, 'You cannot deactivate your own account.')
        return redirect('accounts:admin_list')
    account.is_active = False
    account.save(update_fields=['is_active'])
    log_action(request, 'Admin Deactivated', account.full_name)
    Token.objects.filter(user=account).delete()
    messages.success(request, f'{account.full_name} can no longer sign in.')
    return redirect('accounts:admin_list')


@superuser_required
@require_POST
def admin_activate(request, pk):
    account = get_object_or_404(Account, pk=pk)
    account.is_active = True
    account.save(update_fields=['is_active'])
    log_action(request, 'Admin Activated', account.full_name)
    messages.success(request, f'{account.full_name} can sign in again.')
    return redirect('accounts:admin_list')


@superuser_required
@require_POST
def admin_delete(request, pk):
    account = get_object_or_404(Account, pk=pk)
    if account.pk == request.user.pk:
        messages.error(request, 'You cannot delete your own account.')
        return redirect('accounts:admin_list')
    if account.is_superuser:
        messages.error(request, 'Change this Super Admin to another role before deleting the account.')
        return redirect('accounts:admin_list')
    name = account.full_name
    log_action(request, 'Admin Deleted', name)
    account.delete()
    messages.success(request, f'Admin "{name}" deleted.')
    return redirect('accounts:admin_list')


@staff_required
def dashboard_home(request):
    refresh_stale_servers()
    servers = list(ServerConfig.objects.select_related('health_status').order_by('name'))
    devices = list(Device.objects.select_related('user', 'server', 'allocated_ip'))
    states  = [d.display_status for d in devices]
    by_server = {s.pk: [d for d in devices if d.server_id == s.pk] for s in servers}
    for server in servers:
        server.device_total = len(by_server[server.pk])

    week_ago  = timezone.now() - timedelta(days=7)
    attention = _attention(servers, devices, week_ago)
    # Hiding a single line would save no space
    shown     = 3 if len(attention) > 4 else 4
    return render(request, 'accounts/dashboard.html', {
        'servers':   servers,
        'attention': attention[:shown],
        'attention_more': attention[shown:],
        'online':    states.count('online'),
        'allowed':   sum(d.has_access for d in devices),
        'blocked':   sum(not d.has_access for d in devices),
        'users':     VPNUser.objects.exclude(status=VPNUser.Status.DELETED).count(),
        'recent':    sorted(devices, key=lambda d: d.created_at, reverse=True)[:6],
        'connected': sorted(
            (d for d in devices if d.is_online), key=lambda d: d.last_contact, reverse=True
        )[:6],
    })


def _attention(servers, devices, week_ago) -> list:
    """Things an admin should act on, worst first. Empty when all is well."""
    items = []
    if servers and monitor_is_late():
        items.append(('warn', 'Background checks are not running',
                      'Alerts, end dates and retries wait until someone opens the app. Start "manage.py monitor --every 60".',
                      reverse('server:list')))
    for s in servers:
        url, health = reverse('server:overview', args=[s.pk]), s.health
        if s.provisioning_status == ServerConfig.ProvisioningStatus.FAILED:
            items.append(('fault', f'Setup of {s.name} failed', 'Open the log to see why.',
                          reverse('server:provisioning_progress', args=[s.pk])))
            continue
        if not s.is_ready:
            continue
        if health.state == 'unreachable':
            items.append(('fault', f'{s.name} cannot be reached', health.last_error, url))
        elif health.state == 'stopped':
            items.append(('fault', f'WireGuard is stopped on {s.name}', health.last_error or 'Nobody can connect.', url))
        elif health.sync_state in ('pending', 'failed'):
            items.append(('warn', f'{s.name} is out of sync', health.sync_error or
                          f'{health.pending_changes} device{"" if health.pending_changes == 1 else "s"} not updated on the server.', url))
        if health.unknown_peers:
            count = len(health.unknown_peers)
            items.append(('warn', f'{count} unknown peer{"" if count == 1 else "s"} on {s.name}',
                          'Can connect, but not managed here.', url))
    waiting = [item.name for item in DeviceRequest.objects.filter(status='waiting')]
    if waiting:
        items.append(('note', f'{len(waiting)} device request{"" if len(waiting) == 1 else "s"} waiting',
                      ', '.join(waiting[:3]) + (' and more' if len(waiting) > 3 else ''), reverse('devices:requests')))
    today  = timezone.localdate()
    ending = [d for d in devices if d.has_access and d.last_day and d.last_day <= today + timedelta(days=7)]
    if ending:
        names = ', '.join(d.name for d in ending[:3]) + (' and more' if len(ending) > 3 else '')
        items.append(('note', f'Access of {len(ending)} device{"" if len(ending) == 1 else "s"} ends within a week',
                      names, reverse('devices:list')))
    never = [d for d in devices if d.display_status == 'never' and d.created_at < week_ago]
    if never:
        items.append(('note', f'{len(never)} device{"" if len(never) == 1 else "s"} never connected',
                      'Added more than a week ago. The setup link may be lost.',
                      reverse('devices:list') + '?status=never'))
    return sorted(items, key=lambda item: ('fault', 'warn', 'note').index(item[0]))

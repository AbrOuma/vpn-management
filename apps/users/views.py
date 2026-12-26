from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.accounts.decorators import staff_required, write_required
from apps.accounts.utils import log_action
from apps.devices.models import Device
from apps.devices.services import KEEPS_TRYING, delete_devices, push
from apps.server.layout import fieldsets
from apps.server.models import ServerConfig
from wireguard.errors import WireGuardError

from .forms import GroupForm, GroupRuleFormSet, VPNUserForm
from .models import Group, VPNUser


@staff_required
def user_list(request):
    users = VPNUser.objects.exclude(status=VPNUser.Status.DELETED).select_related('group').annotate(
        device_total=Count('devices'),
    ).order_by('full_name')
    return render(request, 'users/list.html', {
        'users': users, 'groups': Group.objects.all(),
    })


def _user_form(request, vpnuser, title, intro, submit, back, word):
    form = VPNUserForm(request.POST or None, instance=vpnuser)
    if request.method == 'POST' and form.is_valid():
        vpnuser = form.save()
        log_action(request, f'User {word}', vpnuser.full_name, f'Email: {vpnuser.email}')
        needs_push = {'group', 'access_until'} & set(form.changed_data)
        errors     = push(_servers_of([vpnuser])) if needs_push and word == 'Updated' else []
        if errors:
            messages.error(request, f'{vpnuser.full_name} saved in the app, but NOT on every server yet. {KEEPS_TRYING} {" ".join(errors)}')
        else:
            messages.success(request, f'{vpnuser.full_name} {word.lower()}.')
        return redirect('users:detail', pk=vpnuser.pk)
    return render(request, 'partials/form_page.html', {
        'form': form, 'title': title, 'back': back, 'submit': submit, 'working': 'Saving',
        'intro': intro, 'aside': 'Good to know',
        'checklist': [
            'Users sign in to the user portal with a link sent to this email', 'They cannot sign in to this dashboard',
            'Add a device for them to give them VPN access',
        ],
        'sections': fieldsets(form, ('', '', ['full_name', 'email', 'group', 'access_until', 'notes'])),
    })


@staff_required
@write_required
def user_add(request):
    return _user_form(request, None, 'Add user', 'Someone who will own devices.', 'Add user', reverse('users:list'), 'Created')


@staff_required
@write_required
def user_edit(request, pk):
    vpnuser = get_object_or_404(VPNUser, pk=pk)
    return _user_form(
        request, vpnuser, f'Edit {vpnuser.full_name}', vpnuser.email, 'Save changes', reverse('users:detail', args=[pk]), 'Updated'
    )


@staff_required
def user_detail(request, pk):
    vpnuser = get_object_or_404(VPNUser.objects.select_related('group'), pk=pk)
    return render(request, 'users/detail.html', {
        'vpnuser': vpnuser,
        'devices': vpnuser.devices.select_related('allocated_ip', 'server', 'user'),
    })


def _devices_of(vpnuser):
    return list(Device.objects.filter(user=vpnuser).select_related('server', 'allocated_ip', 'user'))


def _servers_of(vpnusers) -> set:
    devices = Device.objects.filter(user__in=vpnusers, server__isnull=False).select_related('server')
    return {d.server for d in devices}


def _set_user_status(request, pk, status, word, result):
    vpnuser = get_object_or_404(VPNUser, pk=pk)
    vpnuser.status = status
    vpnuser.save(update_fields=['status', 'updated_at'])
    log_action(request, f'User {word}', vpnuser.full_name)
    errors = push(_servers_of([vpnuser]))
    if errors:
        messages.error(
            request,
            f'{vpnuser.full_name} is {word.lower()} in the app, but NOT on every server yet. '
            f'{KEEPS_TRYING} {" ".join(errors)}'
        )
    else:
        messages.success(request, f'{vpnuser.full_name} {result}')
    return redirect('users:detail', pk=pk)


@staff_required
@write_required
@require_POST
def user_suspend(request, pk):
    return _set_user_status(
        request, pk, VPNUser.Status.SUSPENDED, 'Suspended', 'is suspended. None of their devices can connect.'
    )


@staff_required
@write_required
@require_POST
def user_activate(request, pk):
    return _set_user_status(
        request, pk, VPNUser.Status.ACTIVE, 'Activated', 'is active again. Their devices can connect as before.'
    )


@staff_required
@write_required
@require_POST
def user_delete(request, pk):
    vpnuser = get_object_or_404(VPNUser, pk=pk)
    name    = vpnuser.full_name
    try:
        delete_devices(_devices_of(vpnuser))
    except WireGuardError as e:
        messages.error(request, f'{name} was not deleted because a server could not remove their devices. {e}')
        return redirect('users:detail', pk=pk)
    vpnuser.delete()
    log_action(request, 'User Deleted', name)
    messages.success(request, f'{name} and their devices were deleted.')
    return redirect('users:list')


@staff_required
def group_list(request):
    groups = Group.objects.annotate(
        user_count=Count('users', filter=~Q(users__status=VPNUser.Status.DELETED), distinct=True),
        rule_count=Count('rules', distinct=True),
    ).order_by('name')
    return render(request, 'users/groups.html', {'groups': groups})


def _destination_hints() -> list:
    """Networks and fixed machines the app knows, offered while typing a destination."""
    hints = {}
    for server in ServerConfig.objects.order_by('name'):
        hints[str(server.network)] = f'All of {server.name}'
        for network in server.extra_routes:
            hints[network] = f'Behind {server.name}'
    for device in Device.objects.select_related('allocated_ip').order_by('name'):
        for network in device.extra_networks:
            hints[network] = f'Behind {device.name}'
        if device.device_type in (Device.DeviceType.SERVER, Device.DeviceType.OTHER):
            hints[device.ip_address] = device.name
    return sorted(hints.items())


def _group_form(request, group, title, word):
    form  = GroupForm(request.POST or None, instance=group)
    rules = GroupRuleFormSet(request.POST or None, instance=form.instance, prefix='rules')
    if request.method == 'POST' and form.is_valid() and rules.is_valid():
        with transaction.atomic():
            group = form.save()
            rules.instance = group
            rules.save()
        count = group.rules.count()
        reach = (f'{count} destination{"" if count == 1 else "s"}' + (' and the internet' if group.internet else '')) if group.limited else 'everything'
        log_action(request, f'Group {word}', group.name, f'Can reach {reach}')
        changed = {'limited', 'internet'} & set(form.changed_data) or rules.has_changed()
        errors  = push(_servers_of(group.users.all())) if changed else []
        if errors:
            messages.error(request, f'{group.name} is saved in the app, but the limits are NOT on every server yet. {KEEPS_TRYING} {" ".join(errors)}')
        else:
            messages.success(request, f'{group.name} saved. Its users can reach {reach}.')
        return redirect('users:groups')
    return render(request, 'users/group_form.html', {
        'form': form, 'rules': rules, 'title': title, 'hints': _destination_hints(),
        'members': group.users.exclude(status=VPNUser.Status.DELETED)[:50] if group else [], 'group': group,
    })


@staff_required
@write_required
def group_add(request):
    return _group_form(request, None, 'Add group', 'Created')


@staff_required
@write_required
def group_edit(request, pk):
    group = get_object_or_404(Group, pk=pk)
    return _group_form(request, group, f'Edit {group.name}', 'Updated')


@staff_required
@write_required
@require_POST
def group_delete(request, pk):
    group = get_object_or_404(Group, pk=pk)
    name  = group.name
    # Without a group these people would suddenly reach everything
    if group.limited and group.users.exists():
        messages.error(request, f'{name} limits what its users can reach, so it was not deleted. Move its users to another group first.')
        return redirect('users:groups')
    group.delete()
    log_action(request, 'Group Deleted', name)
    messages.success(request, f'{name} deleted. Its users were kept.')
    return redirect('users:groups')

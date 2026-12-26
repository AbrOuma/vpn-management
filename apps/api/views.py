from django.contrib.auth import authenticate, get_user_model
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.authtoken.models import Token
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.accounts.two_step import check_code
from apps.accounts.utils import log_action
from apps.devices.models import Device
from apps.devices.services import create_device, delete_devices, push, set_status
from apps.invites.services import generate_client_config
from apps.server.models import ServerConfig
from apps.server.services import refresh_server
from apps.users.models import VPNUser
from wireguard.errors import WireGuardError
from wireguard.manager import WireGuardManager

from .permissions import IsAdminOrDeviceOwner, IsAdminUser, IsSuperAdmin
from .serializers import AccountSerializer, DeviceSerializer, ServerSerializer, VPNUserSerializer

User = get_user_model()


def problem(message, code=status.HTTP_400_BAD_REQUEST):
    return Response({'error': str(message)}, status=code)


def server_problem(errors):
    return problem(' '.join(errors), status.HTTP_502_BAD_GATEWAY)


# Auth

class EmailTokenView(APIView):
    authentication_classes = []
    permission_classes     = []
    throttle_classes       = [ScopedRateThrottle]
    throttle_scope         = 'token'

    def post(self, request):
        email, password = request.data.get('email'), request.data.get('password')
        if not email or not password:
            return problem('Email and password required')
        user = authenticate(request, username=email, password=password)
        if not user:
            return problem('Invalid credentials', status.HTTP_401_UNAUTHORIZED)
        if user.totp_enabled and not check_code(user, str(request.data.get('code') or '')):
            return problem(
                'This account uses two-step sign-in. Send a current "code" too, or create the token in the dashboard.',
                status.HTTP_401_UNAUTHORIZED,
            )
        return Response({'token': Token.objects.get_or_create(user=user)[0].key})


# Servers

class ServerListView(generics.ListAPIView):
    serializer_class   = ServerSerializer
    permission_classes = [IsAdminUser]
    queryset           = ServerConfig.objects.select_related('health_status').order_by('name')


class ServerDetailView(generics.RetrieveDestroyAPIView):
    serializer_class   = ServerSerializer
    permission_classes = [IsAdminUser]
    queryset           = ServerConfig.objects.all()

    def perform_destroy(self, server):
        log_action(self.request, 'Server Deleted', server.name, 'Removed from the app only, through the API')
        server.delete()


class ServerSyncView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request, pk):
        server = get_object_or_404(ServerConfig, pk=pk)
        try:
            result = WireGuardManager(server).apply(start=True)
        except WireGuardError as e:
            return server_problem([str(e)])
        log_action(request, 'Server Synced', server.name, 'Through the API')
        return Response({
            'status': 'synced', 'peers': result['peers'], 'removed': result['removed'],
            'unknown_peers': len(result['unknown']),
        })


class ServerHealthView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request, pk):
        server = get_object_or_404(ServerConfig, pk=pk)
        health = refresh_server(server)
        if not health.reachable:
            return server_problem([health.last_error])
        return Response({
            'running':         health.state == 'up',
            'stats_updated':   server.devices.filter(on_server=True).count(),
            'peers_online':    health.peers_online,
            'sync_state':      health.sync_state,
            'pending_changes': health.pending_changes,
            'unknown_peers':   len(health.unknown_peers),
        })


# Devices

def visible_devices(user):
    """Admins see every device. Other accounts see devices of the VPN user with their email."""
    devices = Device.objects.select_related('server', 'user', 'allocated_ip').order_by('name')
    return devices if user.is_staff else devices.filter(user__email__iexact=user.email)


class DeviceListView(generics.ListCreateAPIView):
    serializer_class   = DeviceSerializer
    permission_classes = [IsAdminOrDeviceOwner]

    def get_queryset(self):
        return visible_devices(self.request.user)

    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            device, errors = create_device(
                data['name'], data.get('device_type', Device.DeviceType.OTHER), data['server'], data.get('user'),
                data.get('traffic', ''), data.get('access_until')
            )
        except ValueError as e:
            return problem(e)
        log_action(request, 'Device Created', device.name, f'Server: {device.server.name}, through the API')
        body = dict(self.get_serializer(device).data)
        if errors:
            # The record exists, so its ID is returned together with the problem
            return Response({**body, 'error': ' '.join(errors)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(body, status=status.HTTP_201_CREATED)


class DeviceDetailView(generics.RetrieveDestroyAPIView):
    serializer_class   = DeviceSerializer
    permission_classes = [IsAdminOrDeviceOwner]

    def get_queryset(self):
        return visible_devices(self.request.user)

    def destroy(self, request, *args, **kwargs):
        device = self.get_object()
        try:
            delete_devices([device])
        except WireGuardError as e:
            return server_problem([str(e)])
        log_action(request, 'Device Deleted', device.name, 'Through the API')
        return Response(status=status.HTTP_204_NO_CONTENT)


class DeviceActionView(APIView):
    permission_classes = [IsAdminUser]

    STATUS = {
        'enable':  (Device.Status.ACTIVE,   'Device Enabled'),
        'disable': (Device.Status.DISABLED, 'Device Disabled'),
        'revoke':  (Device.Status.REVOKED,  'Device Revoked'),
    }

    def post(self, request, pk, action):
        device = get_object_or_404(Device.objects.select_related('server', 'user', 'allocated_ip'), pk=pk)
        new, label = self.STATUS[action]
        if device.status == Device.Status.REVOKED and action != 'revoke':
            return problem('A revoked device cannot be changed.')
        errors = set_status([device], new)
        log_action(request, label, device.name, 'Through the API')
        if errors:
            return server_problem(errors)
        return Response({'status': str(new)})


class DeviceConfigView(APIView):
    permission_classes = [IsAdminOrDeviceOwner]

    def get(self, request, pk):
        # The config holds a private key, so reading it is not a read-only action
        if request.user.is_staff and not request.user.can_write:
            return problem('Your account is read-only.', status.HTTP_403_FORBIDDEN)
        device = get_object_or_404(visible_devices(request.user), pk=pk)
        if not request.user.is_staff and not device.has_access:
            return problem('This device has no access.', status.HTTP_403_FORBIDDEN)
        try:
            config = generate_client_config(device)
        except WireGuardError as e:
            return problem(e, status.HTTP_409_CONFLICT)
        log_action(request, 'Device Config Viewed', device.name, 'Through the API')
        return Response({'config': config})


# VPN users, the people who own devices

class VPNUserListView(generics.ListCreateAPIView):
    serializer_class   = VPNUserSerializer
    permission_classes = [IsAdminUser]
    queryset           = VPNUser.objects.exclude(status=VPNUser.Status.DELETED).order_by('email')

    def perform_create(self, serializer):
        vpnuser = serializer.save()
        log_action(self.request, 'User Created', vpnuser.full_name, 'Through the API')


class VPNUserDetailView(generics.RetrieveAPIView):
    serializer_class   = VPNUserSerializer
    permission_classes = [IsAdminUser]
    queryset           = VPNUser.objects.exclude(status=VPNUser.Status.DELETED)


class VPNUserActionView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request, pk, action):
        vpnuser = get_object_or_404(VPNUser, pk=pk)
        suspend = action == 'suspend'
        vpnuser.status = VPNUser.Status.SUSPENDED if suspend else VPNUser.Status.ACTIVE
        vpnuser.save(update_fields=['status', 'updated_at'])
        log_action(request, 'User Suspended' if suspend else 'User Activated', vpnuser.full_name, 'Through the API')
        errors = push({d.server for d in vpnuser.devices.select_related('server') if d.server})
        if errors:
            return server_problem(errors)
        return Response({'status': 'suspended' if suspend else 'activated'})


# Admin accounts

class AccountListView(generics.ListAPIView):
    serializer_class   = AccountSerializer
    permission_classes = [IsSuperAdmin]
    queryset           = User.objects.order_by('email')


class AccountDetailView(generics.RetrieveAPIView):
    serializer_class   = AccountSerializer
    permission_classes = [IsSuperAdmin]
    queryset           = User.objects.all()


class AccountActionView(APIView):
    permission_classes = [IsSuperAdmin]

    def post(self, request, pk, action):
        account = get_object_or_404(User, pk=pk)
        suspend = action == 'suspend'
        if suspend and account.pk == request.user.pk:
            return problem('You cannot suspend your own account.')
        account.is_active = not suspend
        account.save(update_fields=['is_active'])
        if suspend:
            Token.objects.filter(user=account).delete()
        log_action(request, 'Admin Deactivated' if suspend else 'Admin Activated', account.full_name, 'Through the API')
        return Response({'status': 'suspended' if suspend else 'activated'})

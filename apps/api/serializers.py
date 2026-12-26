from django.contrib.auth import get_user_model
from rest_framework import serializers

from apps.devices.models import Device
from apps.server.models import ServerConfig
from apps.users.models import VPNUser


class ServerSerializer(serializers.ModelSerializer):
    state        = serializers.CharField(source='health.state', read_only=True)
    sync_state   = serializers.CharField(source='health.sync_state', read_only=True)
    peers_online = serializers.IntegerField(source='health.peers_online', read_only=True)
    checked_at   = serializers.DateTimeField(source='health.checked_at', read_only=True)

    class Meta:
        model  = ServerConfig
        fields = [
            'id', 'name', 'interface_name', 'public_ip', 'listen_port', 'vpn_subnet', 'server_ip', 'address',
            'public_key', 'dns_servers', 'mtu', 'provisioning_status', 'state', 'sync_state', 'peers_online',
            'checked_at', 'created_at', 'updated_at',
        ]
        read_only_fields = fields


class DeviceSerializer(serializers.ModelSerializer):
    server_name = serializers.CharField(source='server.name', read_only=True)
    user_email  = serializers.EmailField(source='user.email', read_only=True)
    ip_address  = serializers.CharField(read_only=True)
    online      = serializers.BooleanField(source='is_online', read_only=True)
    has_access  = serializers.BooleanField(read_only=True)
    server      = serializers.PrimaryKeyRelatedField(queryset=ServerConfig.objects.all())
    user        = serializers.PrimaryKeyRelatedField(
        queryset=VPNUser.objects.filter(status=VPNUser.Status.ACTIVE), required=False, allow_null=True
    )

    class Meta:
        model  = Device
        fields = [
            'id', 'name', 'device_type', 'status', 'has_access', 'online', 'ip_address', 'public_key', 'server',
            'server_name', 'user', 'user_email', 'traffic', 'access_until', 'last_handshake', 'last_seen', 'bytes_received', 'bytes_sent', 'created_at',
        ]
        read_only_fields = ['id', 'status', 'public_key', 'last_handshake', 'last_seen', 'bytes_received', 'bytes_sent', 'created_at']


class VPNUserSerializer(serializers.ModelSerializer):
    class Meta:
        model  = VPNUser
        fields = ['id', 'full_name', 'email', 'group', 'access_until', 'status', 'created_at']
        read_only_fields = ['id', 'status', 'created_at']

    def validate_email(self, value):
        value = value.lower()
        if VPNUser.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError('Another user already has this email.')
        return value


class AccountSerializer(serializers.ModelSerializer):
    class Meta:
        model  = get_user_model()
        fields = ['id', 'full_name', 'email', 'role', 'is_active', 'is_staff', 'created_at']
        read_only_fields = fields

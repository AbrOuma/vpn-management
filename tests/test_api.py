from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from apps.accounts.models import Account
from apps.devices.models import Device
from apps.devices.services import create_device
from apps.server.models import ServerConfig

from .base import AppTest


class Api(AppTest):
    def api(self, account):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Token {Token.objects.get_or_create(user=account)[0].key}')
        return client

    def test_read_only_can_look_but_not_touch(self):
        api, device, server = self.api(self.read_only), self.device.pk, self.server.pk
        self.assertEqual(api.get('/api/v1/devices/').status_code, 200)
        self.assertEqual(api.get('/api/v1/servers/').status_code, 200)
        for method, url in [
            ('post', f'devices/{device}/disable/'), ('post', f'devices/{device}/revoke/'), ('delete', f'devices/{device}/'),
            ('post', 'devices/'), ('delete', f'servers/{server}/'), ('post', f'servers/{server}/sync/'),
            ('get', f'devices/{device}/config/'), ('post', 'vpn-users/'), ('get', 'users/'),
        ]:
            with self.subTest(url):
                self.assertEqual(getattr(api, method)(f'/api/v1/{url}').status_code, 403)
        self.assertTrue(self.on_server())

    def test_onboarding_and_offboarding(self):
        api  = self.api(self.net_admin)
        user = api.post('/api/v1/vpn-users/', {'full_name': 'New', 'email': 'new@example.com'}).json()
        made = api.post('/api/v1/devices/', {'name': 'PC', 'device_type': 'laptop', 'server': self.server.pk, 'user': user['id']})
        self.assertEqual(made.status_code, 201)
        device = Device.objects.get(pk=made.json()['id'])
        self.assertTrue(self.on_server(device))
        self.assertIn('PrivateKey', api.get(f'/api/v1/devices/{device.pk}/config/').json()['config'])
        self.assertEqual(api.post(f'/api/v1/vpn-users/{user["id"]}/suspend/').json(), {'status': 'suspended'})
        self.assertFalse(self.on_server(device))
        self.assertEqual(api.post(f'/api/v1/devices/{device.pk}/revoke/').json(), {'status': 'revoked'})
        self.assertEqual(api.post(f'/api/v1/devices/{device.pk}/enable/').status_code, 400)
        self.assertEqual(api.delete(f'/api/v1/devices/{device.pk}/').status_code, 204)

    def test_health_sync_and_errors(self):
        api = self.api(self.net_admin)
        self.assertTrue(api.get(f'/api/v1/servers/{self.server.pk}/health/').json()['running'])
        self.assertEqual(api.post(f'/api/v1/servers/{self.server.pk}/sync/').json()['status'], 'synced')
        self.fake.reachable = False
        for response in (api.get(f'/api/v1/servers/{self.server.pk}/health/'),
                         api.post(f'/api/v1/servers/{self.server.pk}/sync/'),
                         api.post(f'/api/v1/devices/{self.device.pk}/disable/')):
            self.assertEqual(response.status_code, 502)
            self.assertIn('Could not reach', response.json()['error'])

    def test_server_with_devices_can_be_deleted(self):
        self.assertEqual(self.api(self.net_admin).delete(f'/api/v1/servers/{self.server.pk}/').status_code, 204)
        self.assertFalse(ServerConfig.objects.exists())

    def test_other_accounts_see_only_their_own_devices(self):
        jane = Account.objects.create_user('jane@example.com', 'a long password 1', full_name='Jane')
        other, _ = create_device('Other', 'phone', self.server)
        api = self.api(jane)
        self.assertEqual([d['name'] for d in api.get('/api/v1/devices/').json()], ['Laptop'])
        self.assertEqual(api.get(f'/api/v1/devices/{other.pk}/config/').status_code, 404)
        self.assertEqual(api.get(f'/api/v1/devices/{self.device.pk}/config/').status_code, 200)
        self.assertEqual(api.get('/api/v1/servers/').status_code, 403)

    def test_admin_accounts_need_a_super_admin(self):
        url = f'/api/v1/users/{self.read_only.pk}/suspend/'
        self.assertEqual(self.api(self.net_admin).post(url).status_code, 403)
        self.assertEqual(self.api(self.super_admin).post(url).status_code, 200)
        own = f'/api/v1/users/{self.super_admin.pk}/suspend/'
        self.assertEqual(self.api(self.super_admin).post(own).status_code, 400)

    def test_token_login(self):
        api  = APIClient()
        data = {'email': 'net@example.com', 'password': 'a long password 1'}
        self.assertIn('token', api.post('/api/v1/auth/token/', data).json())
        self.assertEqual(api.post('/api/v1/auth/token/', {**data, 'password': 'x'}).status_code, 401)
        self.assertEqual(APIClient().get('/api/v1/devices/').status_code, 401)

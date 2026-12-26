import base64
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.test import SimpleTestCase

ROOT   = Path(__file__).resolve().parent.parent
OLD    = {'accounts': '0002', 'devices': '0002', 'invites': '0001', 'server': '0007', 'users': '0002'}
SECRET = 'the secret key of the old site, long enough'


def old_encrypt(text):
    nonce = os.urandom(12)
    return base64.b64encode(nonce + AESGCM((SECRET.encode() * 2)[:32]).encrypt(nonce, text.encode(), None)).decode()


class CopyDatabase(SimpleTestCase):
    """Runs the real commands on two files: one made by the old version, one empty."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.old, self.new = Path(folder.name, 'old.sqlite3'), Path(folder.name, 'new.sqlite3')
        self.env_file = Path(folder.name, 'old.env')
        self.env_file.write_text(f'OTHER=1\nDATABASE_URL="sqlite:///{self.old.as_posix()}"\n')
        for app, number in OLD.items():
            self.manage(self.old, 'migrate', app, number)
        self.fill()

    def fill(self):
        db = sqlite3.connect(self.old)
        self.addCleanup(db.close)
        now = '2025-01-02 03:04:05'

        def insert(table, **values):
            # Columns that do not matter here get an empty value
            for _, name, kind, required, default, key in db.execute(f'PRAGMA table_info({table})').fetchall():
                if required and not key and name not in values:
                    values[name] = now if 'date' in kind else 0 if 'int' in kind or 'bool' in kind else ''
            db.execute(f'INSERT INTO {table} ({",".join(values)}) VALUES ({",".join("?" * len(values))})', [*values.values()])

        insert('accounts_account', id=7, email='admin@example.com', password='hash', is_active=1)
        insert('users_department', id=3, name='Operations')
        insert('users_vpnuser', id='4' * 32, email='jane@example.com', full_name='Jane', department_id=3, status='active')
        insert('server_serverconfig', id=5, name='Hub', server_ip='10.0.0.1', public_ip='192.0.2.1',
               private_key=old_encrypt('server key'), ssh_key_encrypted=old_encrypt('ssh key'))
        insert('server_ipallocation', id=6, server_id=5, ip_address='10.0.0.2', status='assigned')
        insert('devices_device', id='9' * 32, name='Laptop', user_id='4' * 32, server_id=5, allocated_ip_id=6, status='active',
               public_key='pub', private_key_encrypted=old_encrypt('device key'), created_at=now)
        db.commit()

    def manage(self, database, *args, secret=SECRET, check=True):
        env = {
            **os.environ, 'DJANGO_SETTINGS_MODULE': 'config.settings.development', 'SECRET_KEY': secret,
            'ENCRYPTION_KEY': 'the new encryption key', 'DATABASE_URL': f'sqlite:///{database.as_posix()}',
        }
        run = subprocess.run([sys.executable, 'manage.py', *args], cwd=ROOT, env=env, capture_output=True, text=True)
        if check:
            self.assertEqual(run.returncode, 0, run.stderr)
        return run

    def copy(self, **kwargs):
        return self.manage(self.new, 'copy_database', '--from-env-file', str(self.env_file), **kwargs)

    def read(self, sql):
        db = sqlite3.connect(self.new)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def test_everything_arrives_and_the_old_database_stays_as_it_was(self):
        before = self.old.read_bytes()
        output = self.copy().stdout
        self.assertIn('All 3 stored keys can be opened', output)
        self.assertIn('Done. 1 admins', output)
        self.assertEqual(self.old.read_bytes(), before)
        self.assertEqual(self.read('SELECT id, email, password FROM accounts_account'), [(7, 'admin@example.com', 'hash')])
        self.assertEqual(self.read('SELECT u.id, g.name FROM users_vpnuser u JOIN users_group g ON g.id = u.group_id'), [('4' * 32, 'Operations')])
        (created, changed, key), = self.read('SELECT created_at, status_changed_at, private_key_encrypted FROM devices_device')
        self.assertTrue(created.startswith('2025-01-02'))
        # Counted from the copy, so no device is disabled for being idle right after the move
        self.assertGreater(changed, '2025-06')
        self.assertTrue(key.startswith('v2:'))
        self.assertIn('copied before', self.copy().stdout)

    def test_the_wrong_secret_key_copies_nothing(self):
        run = self.copy(secret='another secret key', check=False)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('SECRET_KEY must be the one of the old site', run.stderr)
        self.assertEqual(self.read('SELECT name FROM sqlite_master'), [])

    def test_the_old_database_is_never_the_target(self):
        self.manage(self.old, 'migrate')
        run = self.manage(self.old, 'copy_database', '--from-env-file', str(self.env_file), check=False)
        self.assertIn('are the same', run.stderr)

    def test_the_health_check_ignores_the_host_name(self):
        with self.settings(ALLOWED_HOSTS=['vpn.example.com']):
            self.assertEqual(self.client.get('/healthz', HTTP_HOST='healthcheck.railway.app').status_code, 200)
            self.assertEqual(self.client.get('/accounts/login/', HTTP_HOST='evil.example').status_code, 400)

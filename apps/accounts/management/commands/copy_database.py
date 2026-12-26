"""
Copy the data of an older installation into a new, empty database, then upgrade it.

The old database is opened read-only, so the old site keeps working and is there
to go back to. Works from PostgreSQL to PostgreSQL or SQLite.
"""
import os
import re
import secrets
import select
import time
from contextlib import contextmanager
from pathlib import Path

import environ
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import InterfaceError, OperationalError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from apps.accounts.models import Account, AuditLog
from apps.devices.models import Device
from wireguard.errors import WireGuardError
from wireguard.key_manager import decrypt

from .setup_email import save

MARK        = 'Data Copied From The Old Version'
SKIP        = {('sessions', 'Session')}
STORED_KEYS = {'server_serverconfig': {'private_key', 'ssh_key_encrypted'}, 'devices_device': {'private_key_encrypted', 'preshared_key_encrypted'}}

ATTEMPTS    = 5
PATIENCE    = 20  # Seconds without a single byte


@contextmanager
def time_limit():
    """PostgreSQL's own library waits forever when the other side goes silent. This gives up after PATIENCE."""
    try:
        import psycopg2
        from psycopg2 import extensions
    except ImportError:
        yield
        return

    def wait(link):
        while (state := link.poll()) != extensions.POLL_OK:
            reading, silent = [link.fileno()], 0
            writing = reading if state == extensions.POLL_WRITE else []
            # In steps of a second, so Ctrl+C also works on Windows
            while not any(select.select([] if writing else reading, writing, [], 1)):
                silent += 1
                if silent >= PATIENCE:
                    raise psycopg2.OperationalError('it stopped answering')

    extensions.set_wait_callback(wait)
    try:
        yield
    finally:
        extensions.set_wait_callback(None)


class Command(BaseCommand):
    help = 'Copy an older installation into this empty database and upgrade it. The old one is only read.'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('--from-env-file', help='Read the address of the old database from DATABASE_URL in this file')

    def handle(self, *args, from_env_file=None, **options):
        source = self.source(from_env_file)
        if not source:
            return
        if not settings.ENCRYPTION_KEY and from_env_file:
            self.create_key()
        if not settings.ENCRYPTION_KEY:
            raise CommandError('Set ENCRYPTION_KEY to a long random text first. It protects all stored keys from now on.')
        connections.databases['old'] = source
        # Everything is read before anything is written, so a lost connection never leaves half a copy
        self.create_database(source)
        if self.done_before():
            return
        newest, apps, rows = self.read_patiently()
        self.write(newest, apps, rows)

        self.stdout.write('Upgrading the copy ...')
        call_command('migrate', interactive=False, verbosity=0)
        call_command('reencrypt_keys', stdout=self.stdout)
        # The old version may never have disabled idle devices. Without this the first check would disable them all at once.
        Device.objects.filter(status=Device.Status.ACTIVE).update(status_changed_at=timezone.now())
        AuditLog.objects.filter(action=MARK).update(detail='Finished')
        self.stdout.write(self.style.SUCCESS(
            f'Done. {Account.objects.count()} admins can sign in as before. The old database was not changed.'
        ))

    def create_key(self):
        """On your own computer the key can simply be created. A host has no file to keep it in."""
        key = secrets.token_urlsafe(48)
        save(settings.BASE_DIR / '.env', {'ENCRYPTION_KEY': key})
        settings.ENCRYPTION_KEY = key
        self.stdout.write('Created an ENCRYPTION_KEY and saved it in .env. The new site needs the same one.')

    # Where from and where to

    def source(self, env_file):
        if env_file:
            text  = Path(env_file).read_text(encoding='utf-8-sig')
            match = re.search(r'^\s*DATABASE_URL\s*=\s*(.+?)\s*$', text, re.M)
            if not match:
                raise CommandError(f'{env_file} has no DATABASE_URL.')
            config = environ.Env.db_url_config(match[1].strip('\'"'))
        elif os.environ.get('COPY_DATABASE_FROM'):
            config = {k: v for k, v in connection.settings_dict.items() if k in ('ENGINE', 'HOST', 'PORT', 'USER', 'PASSWORD')}
            config['NAME'] = os.environ['COPY_DATABASE_FROM']
        else:
            return None
        same = ('ENGINE', 'HOST', 'PORT', 'NAME')
        if all(str(config.get(k) or '') == str(connection.settings_dict.get(k) or '') for k in same):
            raise CommandError('The old and the new database are the same. Give the new one another name in DATABASE_URL.')
        config = {**connections.databases['default'], 'OPTIONS': {}, 'CONN_MAX_AGE': 0, 'TEST': {}, **config}
        if config['ENGINE'].endswith('postgresql'):
            # The database itself refuses every change
            config['OPTIONS'] = {
                'connect_timeout': 20,
                'options': '-c default_transaction_read_only=on -c default_transaction_isolation=repeatable\\ read',
            }
        return config

    def create_database(self, source):
        """On the same PostgreSQL server the new database may not exist yet."""
        new = connection.settings_dict
        if not new['ENGINE'].endswith('postgresql') or (new['HOST'], new['PORT']) != (source['HOST'], source['PORT']):
            return
        import psycopg2
        link = psycopg2.connect(host=new['HOST'], port=new['PORT'] or 5432, user=new['USER'], password=new['PASSWORD'], dbname=source['NAME'])
        try:
            link.autocommit = True
            with link.cursor() as cursor:
                cursor.execute('SELECT 1 FROM pg_database WHERE datname = %s', [new['NAME']])
                if not cursor.fetchone():
                    name = connection.ops.quote_name(new['NAME'])
                    cursor.execute(f'CREATE DATABASE {name} TEMPLATE template0')
                    self.stdout.write(f'Created the database {new["NAME"]}.')
        finally:
            link.close()

    def done_before(self) -> bool:
        tables = connection.introspection.table_names()
        if 'accounts_account' not in tables:
            return False
        with connection.cursor() as cursor:
            cursor.execute('SELECT COUNT(*) FROM accounts_account')
            accounts = cursor.fetchone()[0]
            cursor.execute('SELECT detail FROM accounts_auditlog WHERE action = %s', [MARK])
            copies = [row[0] for row in cursor.fetchall()]
        if 'Finished' in copies:
            self.stdout.write('The data was copied before, so nothing is copied again.')
            return True
        if accounts and not copies:
            raise CommandError('The new database already has admins, so nothing was copied. Use an empty database.')
        return False

    # The copy

    def read_patiently(self):
        """Connections over the internet can go silent without an error. Notice it and start the reading again."""
        for attempt in range(1, ATTEMPTS + 1):
            try:
                with time_limit(), transaction.atomic('old'):
                    return self.read()
            except (OperationalError, InterfaceError) as e:
                problem = (str(e).strip().splitlines() or ['the connection was lost'])[0]
            finally:
                connections['old'].close()
            if attempt < ATTEMPTS:
                self.stdout.write(f'No answer from the old database. Trying again ({attempt + 1} of {ATTEMPTS}) ...')
                time.sleep(3)
        raise CommandError(
            f'The old database cannot be read: {problem}\n'
            'Nothing was changed. Switch off any VPN on this computer or use another network, then try again.'
        )

    def read(self):
        """Returns the newest migrations of the old database, its models, and the rows of each model."""
        old    = connections['old']
        tables = old.introspection.table_names()
        if 'accounts_account' not in tables:
            raise CommandError('The old database has no data of this app.')
        self.check_keys(tables)

        loader  = MigrationLoader(None)
        nodes   = loader.graph.node_map
        applied = {key for key in MigrationRecorder(old).applied_migrations() if key in nodes}
        newest  = [
            key for key in applied
            if not any(child.key[0] == key[0] and child.key in applied for child in nodes[key].children)
        ]
        apps, rows = loader.project_state(newest).apps, {}
        for model in apps.get_models(include_auto_created=True):
            meta = model._meta
            if not meta.managed or meta.proxy or meta.db_table not in tables or (meta.app_label, meta.object_name) in SKIP:
                continue
            rows[model] = list(model._base_manager.using('old').all())
            if rows[model] and meta.app_label not in ('auth', 'contenttypes', 'admin'):
                self.stdout.write(f'  {len(rows[model]):>6}  {meta.verbose_name_plural}')
        return newest, apps, rows

    def write(self, newest, apps, rows):
        """Create the tables as the old version had them, and fill them."""
        with connection.cursor() as cursor:
            # done_before() made sure that nobody uses this database, so this only clears a start without data or an interrupted copy
            if connection.vendor == 'postgresql':
                cursor.execute('DROP SCHEMA public CASCADE')
                cursor.execute('CREATE SCHEMA public')
            elif connection.introspection.table_names():
                raise CommandError(f'{connection.settings_dict["NAME"]} is not empty. Delete the file and try again.')
        MigrationExecutor(connection).migrate(newest)

        with transaction.atomic():
            # Creating the tables also adds a few rows, such as permissions
            for model in rows:
                model._base_manager.using('default').all().delete()
            for model, items in rows.items():
                for field in model._meta.local_fields:
                    # Keep the times of the old rows
                    if hasattr(field, 'auto_now'):
                        field.auto_now = field.auto_now_add = False
                model._base_manager.using('default').bulk_create(items, batch_size=500)
                count = model._base_manager.using('default').count()
                if count != len(items):
                    raise CommandError(f'{model._meta.db_table}: {len(items)} rows in the old database, {count} copied. Nothing was kept.')
            with connection.cursor() as cursor:
                for sql in connection.ops.sequence_reset_sql(no_style(), list(rows)):
                    cursor.execute(sql)
            # Marked as unfinished until the upgrade is done, so an interrupted copy starts again
            apps.get_model('accounts', 'AuditLog')._base_manager.create(
                actor=None, action=MARK, target='', detail='Unfinished', timestamp=timezone.now(),
            )

    def check_keys(self, old_tables):
        """Every stored key must open with the SECRET_KEY of the old site, or devices could never be managed again."""
        old, good, bad = connections['old'], 0, set()
        for table, names in STORED_KEYS.items():
            if table not in old_tables:
                continue
            with old.cursor() as cursor:
                columns = {c.name for c in old.introspection.get_table_description(cursor, table)} & names
                for column in sorted(columns):
                    cursor.execute(f'SELECT name, {column} FROM {table}')
                    for name, value in cursor.fetchall():
                        if not value:
                            continue
                        try:
                            decrypt(value)
                            good += 1
                        except WireGuardError:
                            bad.add(name)
        if bad:
            raise CommandError(
                f'The stored keys of {len(bad)} servers or devices cannot be opened ({", ".join(sorted(bad)[:5])}). '
                'SECRET_KEY must be the one of the old site. Nothing was copied.'
            )
        self.stdout.write(f'All {good} stored keys can be opened.')

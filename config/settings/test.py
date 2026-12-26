import os

os.environ.setdefault('SECRET_KEY', 'test-secret-key-that-is-long-enough-for-tests')
# Tests must not depend on the settings of the person who runs them
os.environ.update(TIME_ZONE='UTC', REQUIRE_TWO_STEP='false', DATA_DIR='')

from .base import *  # noqa: E402, F403

SECRET_KEY       = os.environ['SECRET_KEY']
ENCRYPTION_KEY   = 'test-encryption-key'
DEBUG            = False
ALLOWED_HOSTS    = ['*']
RUN_TASKS_INLINE = True
IDLE_DEVICE_DAYS = 30

DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}
if os.environ.get('TEST_DATABASE_URL'):
    import environ
    DATABASES = {'default': environ.Env.db_url_config(os.environ['TEST_DATABASE_URL'])}

EMAIL_THROUGH      = 'Test'
EMAIL_BACKEND      = 'django.core.mail.backends.locmem.EmailBackend'
DEFAULT_FROM_EMAIL = 'vpn@example.com'
PASSWORD_HASHERS   = ['django.contrib.auth.hashers.MD5PasswordHasher']
LOGGING            = {'version': 1, 'disable_existing_loggers': True}

from .base import *  # noqa: F403
from .base import BASE_DIR, ENCRYPTION_KEY, SECRET_KEY, env, stored_key
from .database import tuned

DEBUG = True

# A fresh copy runs without any configuration
if not SECRET_KEY:
    SECRET_KEY     = stored_key(BASE_DIR / 'data', 'secret_key')
    ENCRYPTION_KEY = ENCRYPTION_KEY or stored_key(BASE_DIR / 'data', 'encryption_key')

ALLOWED_HOSTS = ['*']

DATABASES = {
    'default': tuned(env.db('DATABASE_URL') if env('DATABASE_URL', default='') else {
        'ENGINE': 'django.db.backends.sqlite3', 'NAME': BASE_DIR / 'db.sqlite3',
    })
}

# Never against a shared database, which has its own monitor
MONITOR_IN_PROCESS = DATABASES['default']['ENGINE'].endswith('sqlite3')

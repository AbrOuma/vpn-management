import os
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import MIDDLEWARE, PUBLIC_URL, SECRET_KEY, env
from .database import tuned

if not SECRET_KEY:
    raise ImproperlyConfigured('Set SECRET_KEY, or DATA_DIR to let the app create and keep its own keys.')

DEBUG         = False
ALLOWED_HOSTS = [h.strip() for h in os.environ.get('ALLOWED_HOSTS', '').split(',') if h.strip()]

DATABASES = {
    'default': tuned(env.db('DATABASE_URL'))
}

# The proxy in front handles HTTPS, so redirecting here would loop
SECURE_PROXY_SSL_HEADER        = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_SSL_REDIRECT            = False
# Browsers drop secure cookies on plain HTTP, so signing in would fail on http://localhost
SESSION_COOKIE_SECURE          = not PUBLIC_URL.startswith('http://')
CSRF_COOKIE_SECURE             = SESSION_COOKIE_SECURE
X_FRAME_OPTIONS                = 'DENY'

CSRF_TRUSTED_ORIGINS = [
    h.strip() for h in os.environ.get('CSRF_TRUSTED_ORIGINS', '').split(',') if h.strip()
]
if PUBLIC_URL:
    # The local names are for the container health check
    ALLOWED_HOSTS += [urlsplit(PUBLIC_URL).hostname, 'localhost', '127.0.0.1']
    CSRF_TRUSTED_ORIGINS.append(PUBLIC_URL)

# Static files served by whitenoise. Finders let it work even before collectstatic has run.
MIDDLEWARE.insert(2, 'whitenoise.middleware.WhiteNoiseMiddleware')
WHITENOISE_USE_FINDERS = True
STORAGES = {
    'default':     {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage'},
}

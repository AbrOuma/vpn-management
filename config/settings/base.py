import os
from pathlib import Path

import environ
from django.contrib.messages import constants as messages

from .keys import stored_key

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Values already in the environment win over the file
environ.Env.read_env(BASE_DIR / '.env')
env = environ.Env()

# With DATA_DIR set, keys that are not given are created once and kept there
DATA_DIR = os.environ.get('DATA_DIR')

SECRET_KEY = os.environ.get('SECRET_KEY') or stored_key(DATA_DIR, 'secret_key')

# Protects the WireGuard and SSH keys in the database
ENCRYPTION_KEY = os.environ.get('ENCRYPTION_KEY')
if not ENCRYPTION_KEY and not os.environ.get('SECRET_KEY'):
    # Someone who only set SECRET_KEY already has data protected by it, so nothing is created then
    ENCRYPTION_KEY = stored_key(DATA_DIR, 'encryption_key')

# The address people open, e.g. https://vpn.example.com
PUBLIC_URL = os.environ.get('PUBLIC_URL', '').strip().rstrip('/')

# Every admin has to set up two-step sign-in
REQUIRE_TWO_STEP = env.bool('REQUIRE_TWO_STEP', default=False)

# Run the background checks inside the web process. Only for running the app on your own computer.
MONITOR_IN_PROCESS = False

# Devices that do not connect for this many days are disabled. 0 turns it off.
IDLE_DEVICE_DAYS = int(os.environ.get('IDLE_DEVICE_DAYS') or 30)

DJANGO_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
]

THIRD_PARTY_APPS = [
    'anymail',
    'rest_framework',
    'rest_framework.authtoken',
]


LOCAL_APPS = [
    'apps.accounts',
    'apps.users',
    'apps.server',
    'apps.devices',
    'apps.invites',
    'apps.portal',
    'apps.api',
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS


REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.TokenAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '20/hour',
        'user': '1000/hour',
        'token': '20/hour',
    },
}


MIDDLEWARE = [
    'config.health.health_check',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'apps.server.context.app_settings',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Links to choose a password work for 48 hours
PASSWORD_RESET_TIMEOUT = 48 * 60 * 60

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
     'OPTIONS': {'min_length': 12}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
# Decides when a day ends, for end dates and usage
TIME_ZONE = os.environ.get('TIME_ZONE') or 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

SESSION_COOKIE_AGE = 60 * 60 * 12

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_USER_MODEL = 'accounts.Account'

# Bootstrap calls the error style "danger"
MESSAGE_TAGS = {messages.ERROR: 'danger'}


# Where to go after login and logout
LOGIN_URL           = '/accounts/login/'
LOGIN_REDIRECT_URL  = '/accounts/dashboard/'
LOGOUT_REDIRECT_URL = '/accounts/login/'


# Email: Resend, SendGrid, any SMTP server, or none. Without email, setup links are copied by hand.
DEFAULT_FROM_EMAIL  = os.environ.get('DEFAULT_FROM_EMAIL') or 'vpn@localhost'
RESEND_API_KEY      = os.environ.get('RESEND_API_KEY')
SENDGRID_API_KEY    = os.environ.get('SENDGRID_API_KEY')
EMAIL_HOST          = os.environ.get('EMAIL_HOST', '')
EMAIL_PORT          = env.int('EMAIL_PORT', default=587)
EMAIL_HOST_USER     = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_SSL       = env.bool('EMAIL_USE_SSL', default=EMAIL_PORT == 465)
EMAIL_USE_TLS       = env.bool('EMAIL_USE_TLS', default=not EMAIL_USE_SSL)
EMAIL_TIMEOUT       = 20
if RESEND_API_KEY:
    EMAIL_BACKEND = 'anymail.backends.resend.EmailBackend'
    ANYMAIL       = {'RESEND_API_KEY': RESEND_API_KEY, 'REQUESTS_TIMEOUT': EMAIL_TIMEOUT}
    EMAIL_THROUGH = 'Resend'
elif SENDGRID_API_KEY:
    EMAIL_BACKEND = 'anymail.backends.sendgrid.EmailBackend'
    ANYMAIL       = {'SENDGRID_API_KEY': SENDGRID_API_KEY, 'REQUESTS_TIMEOUT': EMAIL_TIMEOUT}
    EMAIL_THROUGH = 'SendGrid'
elif EMAIL_HOST:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_THROUGH = EMAIL_HOST
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
    EMAIL_THROUGH = ''


# Logging
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,

    'formatters': {
        'verbose': {
            'format': '{asctime} {levelname} {name} {message}',
            'style': '{',
        },
        'simple': {
            'format': '{levelname} {message}',
            'style': '{',
        },
    },

    'handlers': {
        'console': {
            'class':     'logging.StreamHandler',
            'formatter': 'simple',
        },
    },

    'loggers': {
        'wireguard': {
            'handlers':  ['console'],
            'level':     'INFO',
            'propagate': False,
        },
        # Connection problems are shown in the app, so the long tracebacks are not needed
        'paramiko': {
            'handlers':  ['console'],
            'level':     'CRITICAL',
            'propagate': False,
        },
        'django': {
            'handlers':  ['console'],
            'level':     'INFO',
            'propagate': False,
        },
    },
}

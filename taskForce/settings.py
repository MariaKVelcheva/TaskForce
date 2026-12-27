import os
from email.utils import formataddr
from pathlib import Path

import dj_database_url
from django.urls import reverse_lazy
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]

DEBUG = os.environ.get("DJANGO_DEBUG", "False") == "True"

ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

# Render sets this variable by itself, with the address it gave the site.
RENDER_HOST = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
if RENDER_HOST:
    ALLOWED_HOSTS.append(RENDER_HOST)

MY_APPS = [
    "taskForce.accounts.apps.AccountsConfig",
    "taskForce.units.apps.UnitsConfig",
    "taskForce.common.apps.CommonConfig",
    "taskForce.comms.apps.CommsConfig",
    "taskForce.tasks.apps.TasksConfig",
    "taskForce.budget.apps.BudgetConfig",
]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
] + MY_APPS

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    # Right after SecurityMiddleware: serves the admin's CSS and JS when DEBUG is off.
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    "taskForce.accounts.middlewares.UserTimeZoneMiddleware",
]

AUTHENTICATION_BACKENDS = [
    "taskForce.accounts.backends.UsernameOrEmailBackend",
    "django.contrib.auth.backends.ModelBackend",
]

ROOT_URLCONF = 'taskForce.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                "taskForce.common.context_processors.unread_count",
                "taskForce.common.context_processors.task_type_counts",
                "taskForce.common.context_processors.active_unit"
            ],
        },
    },
]

WSGI_APPLICATION = 'taskForce.wsgi.application'

# In production, DATABASE_URL holds the whole connection in one line.
# Without it (on your own computer), the separate DB_* variables are used.
DATABASE_URL = os.environ.get("DATABASE_URL")

if DATABASE_URL:
    DATABASES = {
        "default": dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=600,
            conn_health_checks=True,
        )
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("DB_NAME", "task_db"),
            "USER": os.environ.get("DB_USER", "postgres"),
            "PASSWORD": os.environ["DB_PASSWORD"],
            "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("DB_PORT", "5432"),
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'Europe/Paris'

USE_I18N = True

USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = reverse_lazy('index')
LOGOUT_REDIRECT_URL = reverse_lazy('index')

# With EMAIL_HOST set, emails are really sent. Without it, they are printed in
# the terminal (on Render: in the logs).
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
if EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    # 2525, because free Render services can't use the usual 587 and 465.
    EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "2525"))
    EMAIL_HOST_USER = os.environ["EMAIL_HOST_USER"]
    EMAIL_HOST_PASSWORD = os.environ["EMAIL_HOST_PASSWORD"]
    EMAIL_USE_TLS = True
    # Give up after 10 seconds instead of blocking the page.
    EMAIL_TIMEOUT = 10
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# formataddr() puts quotes around the name. Without them, the colon in "Task:"
# makes the address invalid, and sending fails.
DEFAULT_FROM_EMAIL = formataddr(
    ("Task: Force!", os.environ.get("EMAIL_FROM", "noreply@taskforce.local"))
)
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24

# Errors go to the terminal, which is what Render shows as the site's logs.
# By default, with DEBUG off, Django only emails them to the admins.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "terminal": {"class": "logging.StreamHandler"},
    },
    "root": {"handlers": ["terminal"], "level": "WARNING"},
}

SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

# Production only: these would break http://127.0.0.1:8000 during development.
if not DEBUG:
    # Render receives the HTTPS request and passes it on as plain HTTP.
    # This header is how Django knows that the visitor used HTTPS.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    # One hour to start with. Raise it once the site has run well for a while.
    SECURE_HSTS_SECONDS = 3600

    # Compresses static files and puts a hash of the content in their names,
    # so browsers can keep them for a long time and still get every new version.
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
        },
    }


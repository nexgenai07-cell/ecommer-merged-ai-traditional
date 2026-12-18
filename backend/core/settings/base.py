"""
Django base settings — shared across development and production.
"""

from pathlib import Path
from datetime import timedelta
import os
import warnings
from corsheaders.defaults import default_headers
from django.core.exceptions import ImproperlyConfigured
import dj_database_url
from dotenv import load_dotenv

# -------------------------------------------------
# BASE DIRECTORY + ENV
# -------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent.parent.parent

load_dotenv()

# -------------------------------------------------
# SECURITY
# -------------------------------------------------

SECRET_KEY = os.getenv('SECRET_KEY', 'unsafe-default-key-change-me')

DEBUG = os.getenv('DEBUG', 'False') == 'True'

ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS', 'localhost,127.0.0.1,.up.railway.app,*').split(',')

SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Stripe configuration
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY")
STRIPE_PUBLISHABLE_KEY = os.environ.get("STRIPE_PUBLISHABLE_KEY")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET")

# -------------------------------------------------
# REDIS
# -------------------------------------------------
# NEW — FIX: moved up from the bottom of the file (was only declared right
# before CACHES) so the SAME value can also be used by CHANNEL_LAYERS below.
# Both the cache (rate limiting + admin pending-actions store) and the
# channel layer (WebSocket group broadcasts, e.g. the admin confirm/cancel
# push) need Redis to work correctly in production — see the comments in
# both blocks below for what silently breaks without it.

REDIS_URL = os.getenv("REDIS_URL", "")

# -------------------------------------------------
# EMAIL (Gmail SMTP)
# -------------------------------------------------
# UPDATED — switched from Resend's HTTP API to Gmail SMTP. Uses Django's
# built-in SMTP EmailBackend. Requires EMAIL_HOST_USER (Gmail address) and
# EMAIL_HOST_PASSWORD (a 16-char Gmail "App Password", NOT the normal
# account password — generate one under Google Account → Security →
# 2-Step Verification → App Passwords).
#
# NOTE: if this app is deployed on Railway, confirm Railway's outbound
# network can actually reach smtp.gmail.com:587 — some Railway plans/
# regions have had trouble reaching Gmail's SMTP host directly, which
# previously caused this same send to hang and crash requests (that's
# why Resend was introduced in the first place). Test this in production
# after deploying before relying on it for checkout notifications.

EMAIL_BACKEND = os.getenv(
    'EMAIL_BACKEND',
    'django.core.mail.backends.smtp.EmailBackend'
)
EMAIL_HOST = os.getenv('EMAIL_HOST', 'smtp.gmail.com')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', 587))
EMAIL_USE_TLS = os.getenv('EMAIL_USE_TLS', 'True') == 'True'
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = os.getenv(
    'DEFAULT_FROM_EMAIL',
    EMAIL_HOST_USER or 'noreply@example.com'
)
EMAIL_TIMEOUT = 30

# NEW: shared secret for the chatbot's server-to-server calls (apps/users/chatbot_views.py).
# Generate once:  python -c "import secrets; print(secrets.token_urlsafe(48))"
# Put the SAME value in the chatbot's .env as CHATBOT_SERVICE_KEY. Empty = endpoints refuse everything.
CHATBOT_SERVICE_KEY = os.getenv('CHATBOT_SERVICE_KEY', '')

FRONTEND_URL = os.getenv(
    'FRONTEND_URL',
    'https://ecommerce-frontend-n7h2.vercel.app/'
).rstrip('/')

# -------------------------------------------------
# APPS
# -------------------------------------------------

INSTALLED_APPS = [
    'daphne',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',

    # NEW — Cloudinary must be registered BEFORE django.contrib.staticfiles
    # so it can correctly hook into the storage system. django-cloudinary-storage
    # provides the MediaCloudinaryStorage backend used below; 'cloudinary' is
    # the underlying SDK app.
    'cloudinary_storage',
    'django.contrib.staticfiles',
    'cloudinary',

    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',

    'apps.users',
    'apps.stores',
    'apps.categories',
    'apps.products',
    'apps.orders',
    'apps.cart',
    'apps.notifications',
    'apps.returns',
    'apps.analytics',
    'apps.ai',
    'apps.social',
    'apps.whatsapp',
    "apps.payments",
]

# -------------------------------------------------
# MIDDLEWARE
# -------------------------------------------------

MIDDLEWARE = [
    'core.checkout_timing.CheckoutTimingMiddleware',  # temporary: checkout timing
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    # NEW (Dec 2026 - multi-country time): runs each request in the time
    # zone sent by the browser in the "X-Timezone" header, so dates/times
    # work correctly for users in any country. See core/middleware.py.
    'core.middleware.UserTimezoneMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'core.urls'

# -------------------------------------------------
# TEMPLATES
# -------------------------------------------------

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'core.wsgi.application'
ASGI_APPLICATION = "core.asgi.application"

# -------------------------------------------------
# DATABASE
# -------------------------------------------------
# UPDATED (Dec 2026 - security): the database username/password used to be
# written here as a fallback connection string. A password inside source
# code is exposed to everyone who can see the code (GitHub, teammates,
# screenshots), so the fallback was removed. The database URL must now
# come from the DATABASE_URL environment variable only:
#   - locally: put  DATABASE_URL=postgresql://...  in your .env file
#   - Railway: set DATABASE_URL in the service's Variables

DATABASE_URL = os.getenv('DATABASE_URL')

if not DATABASE_URL:
    raise ImproperlyConfigured(
        "DATABASE_URL is not set. Add DATABASE_URL=postgresql://... to your "
        ".env file (local) or to the Railway service variables (production)."
    )

DATABASES = {
    "default": dj_database_url.parse(
        DATABASE_URL,
        conn_max_age=600,
        ssl_require=True,
    )
}

# -------------------------------------------------
# AUTH
# -------------------------------------------------

AUTH_USER_MODEL = 'users.User'

# -------------------------------------------------
# PASSWORD VALIDATION
# -------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'
    },
]

# -------------------------------------------------
# REST FRAMEWORK
# -------------------------------------------------

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticatedOrReadOnly',
    ),
    "DEFAULT_PAGINATION_CLASS": "core.pagination.StandardResultsPagination",
    "PAGE_SIZE": 10,
    "DEFAULT_THROTTLE_RATES": {
        "chat_user": "60/min",
        "chat_anon": "60/min",
        # NEW: chatbot server-to-server endpoints (all calls share the chatbot server's IP,
        # so these are global safety nets; per-number / per-email limits are in chatbot_views.py)
        "chatbot_link": "60/min",
        "chatbot_exchange": "300/min",
    },
}

# -------------------------------------------------
# JWT
# -------------------------------------------------

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=60),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
}

# -------------------------------------------------
# CORS & CSRF
# -------------------------------------------------

# 1. CORS: Sab origins allow karne ke liye
CORS_ALLOW_ALL_ORIGINS = True

CORS_ALLOW_HEADERS = list(default_headers) + [
    "x-cart-session",
    # NEW (Dec 2026 - multi-country time): the frontend sends the user's
    # time zone name (e.g. "Asia/Karachi") in this header on every call.
    "x-timezone",
    "x-order-token",
]

CORS_ALLOWED_ORIGINS = [
    "https://ecommerce-frontend-n7h2.vercel.app",
    "http://localhost:3000",
]
if os.getenv('CORS_ALLOWED_ORIGINS'):
    CORS_ALLOWED_ORIGINS.extend([o.strip() for o in os.getenv('CORS_ALLOWED_ORIGINS').split(',') if o.strip()])

# 2. CSRF: Wildcard HTTP/HTTPS domains allow karne ke liye
CSRF_TRUSTED_ORIGINS = [
    "http://*",
    "https://*",
    "https://ecommerce-frontend-n7h2.vercel.app",
    "http://localhost:3000",
]

if os.getenv('CSRF_TRUSTED_ORIGINS'):
    CSRF_TRUSTED_ORIGINS.extend([o.strip() for o in os.getenv('CSRF_TRUSTED_ORIGINS').split(',') if o.strip()])
# -------------------------------------------------
# CHANNELS
# -------------------------------------------------
# FIX: was hardcoded to InMemoryChannelLayer, which only delivers
# channel_layer.group_send() messages to consumers running in the SAME
# process. apps/ai/admin_action_views.py (ConfirmAdminActionView /
# CancelAdminActionView — plain synchronous DRF requests, NOT WebSocket
# consumers) now pushes the admin confirm/cancel result to the open
# "admin_chat_<session_key>" WebSocket group via group_send(). If Railway
# ever runs more than one worker/process — or the HTTP request and the
# WebSocket connection simply land on different processes — those pushed
# messages would silently vanish (no error, the admin's chat would just
# never update). Redis-backed channel layer fixes this by sharing group
# membership/messages across processes, using the same REDIS_URL already
# configured for CACHES below.
#
# Requires the `channels_redis` package (pip install channels_redis /
# add to requirements.txt) — falls back to InMemoryChannelLayer only when
# REDIS_URL isn't set (e.g. local dev without Redis running).
#
# UPDATE — FIX for "TimeoutError: Timeout reading from ...upstash.io:6379":
# Upstash (a serverless Redis) silently drops idle TCP connections after a
# short period. channels_redis keeps a small pool of long-lived connections
# open for pub/sub, so once Upstash kills one from its side, the next read
# on that dead socket just hangs until Python's own timeout fires — which
# is exactly the crash-on-every-connection behaviour reported. Passing
# these extra per-host options makes the underlying redis-py client detect
# dead sockets and reconnect instead of hanging:
#   - socket_keepalive: keeps the OS-level TCP connection alive so idle
#     sockets aren't silently dropped without either side noticing.
#   - socket_connect_timeout / socket_timeout: bound how long a single
#     operation can hang before redis-py raises promptly instead of the
#     connection hanging indefinitely.
#   - retry_on_timeout: on a timeout, redis-py retries the operation on a
#     fresh connection instead of just propagating the crash upward.
#   - health_check_interval: periodically pings idle connections in the
#     pool so a dead one is caught and replaced before a real message needs
#     to go through it.

if REDIS_URL:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [{
                    "address": REDIS_URL,
                    "socket_keepalive": True,
                    "socket_connect_timeout": 25,
                    "socket_timeout": 25,
                    "retry_on_timeout": True,
                    "health_check_interval": 30,
                }],
            },
        },
    }
else:
    warnings.warn(
        "REDIS_URL not set — falling back to InMemoryChannelLayer. "
        "WebSocket group broadcasts (e.g. admin confirm/cancel push) will "
        "only work within a single process. Set REDIS_URL in production.",
        RuntimeWarning,
    )
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
        },
    }

# -------------------------------------------------
# INTERNATIONALIZATION
# -------------------------------------------------
# UPDATED (Dec 2026 - multi-country time): TIME_ZONE used to be fixed to
# 'Asia/Karachi', so the whole system behaved as if every user was in
# Pakistan. Now:
#   - the database always stores time in UTC (USE_TZ = True),
#   - coupon expiry / payment deadlines are always checked with the SERVER
#     clock (timezone.now()), never the user's device clock,
#   - each request runs in the caller's own time zone, taken from the
#     "X-Timezone" header by core.middleware.UserTimezoneMiddleware,
#   - TIME_ZONE below is only the DEFAULT, used when no valid header is
#     sent and for background jobs / management commands (e.g. the
#     expired-coupon notification to admins). It defaults to UTC; to make
#     those background messages show Pakistan time set the environment
#     variable TIME_ZONE=Asia/Karachi.

LANGUAGE_CODE = 'en-us'
TIME_ZONE = os.getenv('TIME_ZONE', 'UTC')
USE_I18N = True
USE_TZ = True

# -------------------------------------------------
# STATIC + MEDIA
# -------------------------------------------------

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

STATICFILES_STORAGE = (
    "whitenoise.storage.CompressedManifestStaticFilesStorage"
)

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# -------------------------------------------------
# CLOUDINARY (media file storage — persists across Railway
# deploys/restarts, unlike local disk which is ephemeral there)
# -------------------------------------------------
CLOUDINARY_STORAGE = {
    'CLOUD_NAME': os.getenv('CLOUDINARY_CLOUD_NAME'),
    'API_KEY': os.getenv('CLOUDINARY_API_KEY'),
    'API_SECRET': os.getenv('CLOUDINARY_API_SECRET'),
}

# Only switch Django's default file storage to Cloudinary when it's
# actually configured (keeps local dev working without Cloudinary creds).
if os.getenv('CLOUDINARY_CLOUD_NAME'):
    DEFAULT_FILE_STORAGE = 'cloudinary_storage.storage.MediaCloudinaryStorage'
else:
    warnings.warn(
        "CLOUDINARY_CLOUD_NAME not set — falling back to local "
        "FileSystemStorage for media uploads. On Railway this storage is "
        "ephemeral and uploaded files (e.g. QR payment proofs) will be "
        "lost on restart/redeploy. Set CLOUDINARY_CLOUD_NAME, "
        "CLOUDINARY_API_KEY and CLOUDINARY_API_SECRET in production.",
        RuntimeWarning,
    )

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# -------------------------------------------------
# CACHE
# -------------------------------------------------
# FIX: previously fell back to DummyCache when REDIS_URL wasn't set.
# DummyCache's get() ALWAYS returns None and set() is a silent no-op — no
# exception is ever raised. That silently disables two security-relevant
# features with zero warning:
#   1. apps/ai/rate_limiting.py — check_rate_limit() reads
#      `cache.get(cache_key) or []`, which is always `[]` with DummyCache,
#      so the sliding-window history never accumulates and the limit can
#      NEVER trip, no matter how large a burst is sent. This matches
#      exactly what was reported: 11 rapid messages, zero rejections.
#   2. apps/ai/admin_tools/pending_actions.py — the admin confirm/cancel
#      preview (action_id) is stored via this same cache; with DummyCache
#      it would never actually persist between requests.
# The rate_limiting.py fail-closed `except Exception` guard doesn't help
# here either, since DummyCache doesn't raise — it just quietly does
# nothing. LocMemCache actually stores data (in-process), so both features
# work correctly for a single-process deployment; Redis is still required
# for correctness across multiple worker processes/replicas — set
# REDIS_URL on Railway for production.

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
        }
    }
else:
    warnings.warn(
        "REDIS_URL not set — falling back to LocMemCache. WS rate "
        "limiting and admin action confirmations will only work correctly "
        "within a single process (data is not shared across workers/"
        "replicas). Set REDIS_URL in production.",
        RuntimeWarning,
    )
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        }
    }

# ============================================
# QDRANT — Vector Database
# ============================================
QDRANT_URL = os.getenv('QDRANT_URL', 'http://localhost:6333')
QDRANT_API_KEY = os.getenv('QDRANT_API_KEY', None)
QDRANT_COLLECTION = 'products'

# ============================================
# GEMINI AI — multiple keys support
# ============================================
GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')

_gemini_keys_raw = os.getenv('GEMINI_API_KEYS', '')
if _gemini_keys_raw:
    GEMINI_API_KEYS = [k.strip() for k in _gemini_keys_raw.split(',') if k.strip()]
elif GEMINI_API_KEY:
    GEMINI_API_KEYS = [GEMINI_API_KEY]
else:
    GEMINI_API_KEYS = []


# ============================================
# GOOGLE OAUTH (Sign in with Google)
# ============================================
GOOGLE_CLIENT_ID = os.getenv('GOOGLE_CLIENT_ID')


# ============================================
# GROQ & INTERNAL API
# ============================================
GROQ_API_KEY = os.getenv('GROQ_API_KEY')
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "")
PORT = os.environ.get('PORT', '8000')
INTERNAL_API_URL = os.getenv('INTERNAL_API_URL', f'http://127.0.0.1:{PORT}')

FRONTEND_ORDERS_PATH = "https://ecommerce-frontend-aevh.vercel.app/account/orders"
import os

SECRET_KEY = os.environ["DJANGO_SECRET_KEY"]
DEBUG = False
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "drf_spectacular_sidecar",
    "apps.accounts.apps.AccountsConfig",
    "apps.staff.apps.StaffConfig",
    "apps.catalog.apps.CatalogConfig",
    "apps.food_profiles.apps.FoodProfilesConfig",
    "apps.inventory",
    "apps.recalls",
    "apps.commerce",
    "kukkuz",
]
MIDDLEWARE = [
    "common.api.django_errors.BusinessAPIErrorMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
API_DOCS_ENABLED = False
RECALL_INTERFACE_ENABLED = os.environ.get("RECALL_INTERFACE_ENABLED", "1") == "1"
CATALOG_SYNTHETIC_PUBLICATION = False
CATALOG_COMMERCIAL_PUBLICATION = False
INVENTORY_COMMERCIAL_RELEASE = False
INVENTORY_RESERVATIONS_ENABLED = False
INVENTORY_CONSUMPTION_ENABLED = False
INVENTORY_LOCK_WAIT_MS = max(
    1, min(5000, int(os.environ.get("INVENTORY_LOCK_WAIT_MS", "1500")))
)
INVENTORY_CLEANUP_BATCH_SIZE = max(
    1, min(100, int(os.environ.get("INVENTORY_CLEANUP_BATCH_SIZE", "25")))
)
CATALOG_MEDIA_ROOT = os.environ.get("CATALOG_MEDIA_ROOT", "/home/kukkuz/catalog-media")
STATIC_URL = "/api-docs-assets/"
TEMPLATES = [
    {"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}
]
ROOT_URLCONF = "kukkuz.urls"
WSGI_APPLICATION = "kukkuz.wsgi.application"
AUTH_USER_MODEL = "accounts.User"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "en"
TIME_ZONE = "UTC"
USE_TZ = True
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 12 * 60 * 60
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = True
STAFF_SESSION_COOKIE_SECURE = True
STAFF_MFA_KEY = os.environ.get("STAFF_MFA_KEY", "")
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
EMAIL_BACKEND = "django.core.mail.backends.dummy.EmailBackend"
DEFAULT_FROM_EMAIL = "Kukkuz <accounts@kukkuz.invalid>"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": os.environ.get("POSTGRES_HOST", "postgres"),
        "PORT": "5432",
        "NAME": os.environ.get("POSTGRES_DB", "kukkuz"),
        "USER": os.environ.get("POSTGRES_USER", "kukkuz"),
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "OPTIONS": {"connect_timeout": 2},
    }
}

if os.environ.get("RECALL_NOTICE_DATABASE_USER"):
    DATABASES["recall_notices"] = {
        **DATABASES["default"],
        "USER": os.environ["RECALL_NOTICE_DATABASE_USER"],
        "PASSWORD": os.environ["RECALL_NOTICE_DATABASE_PASSWORD"],
    }

if os.environ.get("INVENTORY_CLEANUP_DATABASE_USER"):
    DATABASES["inventory_cleanup"] = {
        **DATABASES["default"],
        "USER": os.environ["INVENTORY_CLEANUP_DATABASE_USER"],
        "PASSWORD": os.environ["INVENTORY_CLEANUP_DATABASE_PASSWORD"],
    }

if os.environ.get("COMMERCE_CLEANUP_DATABASE_USER"):
    DATABASES["commerce_cleanup"] = {
        **DATABASES["default"],
        "USER": os.environ["COMMERCE_CLEANUP_DATABASE_USER"],
        "PASSWORD": os.environ["COMMERCE_CLEANUP_DATABASE_PASSWORD"],
    }

COMMERCE_QUOTES_ENABLED = False
COMMERCE_QUOTE_SECONDS = min(
    900, max(1, int(os.environ.get("COMMERCE_QUOTE_SECONDS", "300")))
)
COMMERCE_RETENTION_SECONDS = max(
    COMMERCE_QUOTE_SECONDS,
    min(604800, int(os.environ.get("COMMERCE_RETENTION_SECONDS", "86400"))),
)
COMMERCE_IP_PER_MINUTE = max(1, int(os.environ.get("COMMERCE_IP_PER_MINUTE", "90")))
COMMERCE_IP_BURST = max(1, int(os.environ.get("COMMERCE_IP_BURST", "20")))
COMMERCE_RATE_PREFIX = "kukkuz:commerce-quotes"

REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
CUSTOMER_RATE_REDIS_URL = os.environ.get(
    "CUSTOMER_RATE_REDIS_URL", "redis://redis:6379/2"
)
CUSTOMER_RATE_PREFIX = "kukkuz:customer-auth"
STAFF_RATE_PREFIX = "kukkuz:staff-auth"
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "redis://redis:6379/1")
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TASK_IGNORE_RESULT = True
CELERY_RESULT_EXPIRES = 300
if "inventory_cleanup" in DATABASES:
    CELERY_BEAT_SCHEDULE = {
        "inventory-reservation-cleanup": {
            "task": "inventory.cleanup_reservations",
            "schedule": 30.0,
            "options": {"expires": 30},
        },
    }

if "commerce_cleanup" in DATABASES:
    CELERY_BEAT_SCHEDULE = globals().get("CELERY_BEAT_SCHEDULE", {})
    CELERY_BEAT_SCHEDULE["commerce-quote-cleanup"] = {
        "task": "commerce.cleanup_quotes",
        "schedule": 60.0,
        "options": {"expires": 60},
    }

REST_FRAMEWORK = {
    "EXCEPTION_HANDLER": "common.api.exceptions.exception_handler",
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}
SPECTACULAR_SETTINGS = {
    "TITLE": "Kukkuz Food Product API",
    "VERSION": "v1",
    "DESCRIPTION": (
        "Customer accounts, staff access, and service health for Kukkuz Food Product. "
        "Customer and staff writes require the CSRF cookie and X-CSRFToken header. "
        "Protected endpoints use their separate browser sessions. Staff login requires TOTP. "
        "Business JSON responses use the shared envelope. Paginated endpoints, "
        "when introduced, will put results, count, next, and previous inside data."
    ),
    "TAGS": [
        {"name": "customer-auth", "description": "Customer identity and sessions."},
        {
            "name": "staff-access",
            "description": "Staff identity, mandatory MFA, roles, and audit.",
        },
        {"name": "health", "description": "Service liveness and readiness probes."},
        {"name": "catalog", "description": "Anonymous catalog browsing and media."},
        {"name": "staff-catalog", "description": "MFA-protected catalog management."},
        {
            "name": "food-information",
            "description": "Approved public food declarations.",
        },
        {
            "name": "staff-food-profiles",
            "description": "MFA-protected food-profile review.",
        },
    ],
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "SWAGGER_UI_SETTINGS": {"persistAuthorization": False, "validatorUrl": None},
    "ENUM_NAME_OVERRIDES": {
        "KindEnum": "apps.food_profiles.models.EvidenceKind",
        "PromotionScopeKind": "apps.commerce.pricing_api.SCOPE_KINDS",
        "CommerceState": "apps.commerce.models.State",
        "StaffRole": "apps.staff.models.STAFF_ROLE_CHOICES",
        "CatalogProductState": "apps.catalog.models.CATALOG_PRODUCT_STATES",
        "FoodCompleteness": "apps.food_profiles.models.FOOD_COMPLETENESS_CHOICES",
        "StateEnum": "apps.food_profiles.models.FOOD_VERSION_STATES",
        "ReservationState": "apps.inventory.models.RESERVATION_STATES",
    },
    "SERVE_INCLUDE_SCHEMA": False,
    "SERVE_AUTHENTICATION": [],
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
}

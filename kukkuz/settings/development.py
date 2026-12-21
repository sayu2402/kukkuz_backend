import os

from .base import *  # noqa: F403

CATALOG_SYNTHETIC_PUBLICATION = os.environ.get("CATALOG_SYNTHETIC_PUBLICATION") == "1"

API_DOCS_ENABLED = True
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
STAFF_SESSION_COOKIE_SECURE = False
EMAIL_BACKEND = "django.core.mail.backends.filebased.EmailBackend"
EMAIL_FILE_PATH = "/home/kukkuz/customer-mail"

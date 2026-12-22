import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "kukkuz.settings.development")
app = Celery("kukkuz", include=["kukkuz.tasks", "apps.inventory.tasks"])
app.config_from_object("django.conf:settings", namespace="CELERY")

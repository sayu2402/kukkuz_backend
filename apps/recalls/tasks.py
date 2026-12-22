from celery import shared_task
from django.core.exceptions import ImproperlyConfigured
from django.db import connections, transaction


@shared_task(
    name="recalls.deliver_synthetic", acks_late=True, reject_on_worker_lost=True
)
def deliver_synthetic() -> int:
    alias = "recall_notices"
    if alias not in connections:
        raise ImproperlyConfigured(
            "Configure a recall notification-only database login."
        )
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        cursor.execute("SELECT public.recall_deliver_synthetic(25)")
        return cursor.fetchone()[0]

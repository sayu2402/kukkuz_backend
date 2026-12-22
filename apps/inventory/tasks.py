from celery import shared_task
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError, connections, transaction


@shared_task(
    name="inventory.cleanup_reservations",
    acks_late=True,
    reject_on_worker_lost=True,
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    max_retries=3,
)
def cleanup_reservations() -> int:
    alias = "inventory_cleanup"
    if alias not in connections:
        raise ImproperlyConfigured(
            "Configure a restricted inventory cleanup database role."
        )
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        cursor.execute(
            "SELECT public.inventory_cleanup_reservations(%s, %s)",
            [settings.INVENTORY_CLEANUP_BATCH_SIZE, settings.INVENTORY_LOCK_WAIT_MS],
        )
        return cursor.fetchone()[0]

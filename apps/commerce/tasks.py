from celery import shared_task
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError, connections, transaction


@shared_task(
    name="commerce.cleanup_quotes",
    acks_late=True,
    reject_on_worker_lost=True,
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    max_retries=3,
)
def cleanup_quotes() -> int:
    alias = "commerce_cleanup"
    if alias not in connections:
        raise ImproperlyConfigured("Configure the restricted quote cleanup login.")
    with transaction.atomic(using=alias), connections[alias].cursor() as cursor:
        cursor.execute("SELECT public.commerce_purge_quotes()")
        return cursor.fetchone()[0]

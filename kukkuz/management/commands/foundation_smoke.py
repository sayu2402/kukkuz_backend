import uuid

from celery.exceptions import CeleryError
from django.core.management.base import BaseCommand, CommandError

from kukkuz.tasks import foundation_smoke


class Command(BaseCommand):
    help = "Prove that a Linux worker executed a real queued foundation task."

    def handle(self, *args, **options):
        nonce = uuid.uuid4().hex
        task = foundation_smoke.delay(nonce)
        try:
            result = task.get(timeout=20)
        except CeleryError as error:
            raise CommandError("The worker did not complete the smoke task") from error
        finally:
            task.forget()

        if (
            not isinstance(result, dict)
            or result.get("nonce") != nonce
            or not result.get("worker")
        ):
            raise CommandError("The worker returned an invalid result")

        self.stdout.write(
            self.style.SUCCESS(f"Worker {result['worker']} executed task {task.id}")
        )

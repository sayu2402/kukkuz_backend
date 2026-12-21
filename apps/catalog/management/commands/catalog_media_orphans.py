from django.core.management.base import BaseCommand

from ...services.media import inspect_orphans


class Command(BaseCommand):
    help = "Count old, unreferenced catalog image files. Pass --apply to remove them."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        count = inspect_orphans(apply=options["apply"])
        action = "removed" if options["apply"] else "found"
        self.stdout.write(f"Catalog orphan files {action}: {count}")

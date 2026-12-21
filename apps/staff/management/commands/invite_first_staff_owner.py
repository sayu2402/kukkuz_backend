from django.core.management.base import BaseCommand, CommandError
from rest_framework.exceptions import ValidationError

from ...serializers import StaffEmailSerializer
from ...services.identity import AccessConflict, bootstrap_owner
from ...services.totp import StaffAuthUnavailable


class Command(BaseCommand):
    help = (
        "Send the initial owner invitation through the configured staff mail channel."
    )

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, **options):
        serializer = StaffEmailSerializer(data={"email": options["email"]})
        try:
            serializer.is_valid(raise_exception=True)
            bootstrap_owner(serializer.validated_data["email"])
        except ValidationError, AccessConflict, StaffAuthUnavailable:
            raise CommandError(
                "Owner invitation could not be issued. Check configuration and bootstrap state."
            ) from None
        self.stdout.write(
            "Owner invitation recorded. Check the configured delivery channel."
        )

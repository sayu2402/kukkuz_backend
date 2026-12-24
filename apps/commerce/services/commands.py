from json import dumps, loads
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.views.decorators.debug import sensitive_variables
from psycopg.types.json import Jsonb
from rest_framework.exceptions import APIException, PermissionDenied

from apps.staff.models import StaffSession


class CommerceConflict(APIException):
    status_code = 409
    default_detail = "The commerce command conflicts with the current state."


@sensitive_variables("session", "values", "canonical")
@transaction.atomic
def execute(
    session: StaffSession,
    resource: str,
    action: str,
    target: UUID | None,
    key: str,
    values: dict,
) -> dict:
    if not settings.CATALOG_SYNTHETIC_PUBLICATION:
        raise PermissionDenied
    canonical = dumps(values, sort_keys=True, default=str)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.commerce_synthetic_command(%s,%s,%s,%s,%s,%s)",
                [
                    session.digest,
                    resource,
                    action,
                    target,
                    key,
                    Jsonb(loads(canonical)),
                ],
            )
            result = cursor.fetchone()[0]
    except DatabaseError as error:
        code = getattr(error.__cause__, "sqlstate", None)
        if code == "42501":
            raise PermissionDenied from None
        if code == "P0002":
            raise Http404 from None
        if code in {"P0509", "23505", "23514", "22001", "22P02"}:
            raise CommerceConflict from None
        raise
    return loads(result) if isinstance(result, str) else result

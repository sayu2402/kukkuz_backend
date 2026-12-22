from hashlib import sha256
from json import dumps

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, connection, transaction
from django.db.models.expressions import RawSQL
from django.http import Http404
from psycopg.types.json import Jsonb
from rest_framework.exceptions import PermissionDenied

from apps.staff.models import StaffSession
from apps.staff.services.identity import lock_active_staff_session

from . import models as m
from .services import MANAGER, OWNER, InventoryConflict, locations_for


def reservation_rows(actor):
    return m.Reservation.objects.filter(location__in=locations_for(actor)).annotate(
        effective_state=RawSQL(
            "(SELECT effective_state FROM public.inventory_effective_reservations("
            "statement_timestamp(), NULL, inventory_reservation.id))",
            (),
        ),
    )


def command(
    session: StaffSession, action: str, key: str, data: dict, target=None
) -> tuple[m.Operation, bool]:
    if action != "cancel" and not settings.INVENTORY_RESERVATIONS_ENABLED:
        raise PermissionDenied
    if action == "consume" and not settings.INVENTORY_CONSUMPTION_ENABLED:
        raise PermissionDenied
    canonical = data.copy()
    if "lines" in canonical:
        canonical["lines"] = sorted(
            canonical["lines"], key=lambda row: row["variant_id"]
        )
    encoded = dumps(
        [action, str(target) if target else None, canonical],
        cls=DjangoJSONEncoder,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = sha256(encoded.encode()).hexdigest()
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('lock_timeout', %s, true)",
                [f"{settings.INVENTORY_LOCK_WAIT_MS}ms"],
            )
            actor = lock_active_staff_session(session)
            if actor.role not in {OWNER, MANAGER} or (
                action == "consume" and actor.role != OWNER
            ):
                raise PermissionDenied
            cursor.execute(
                "SELECT * FROM public.inventory_reservation_command("
                "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    actor.pk,
                    action,
                    key,
                    digest,
                    data["reason"],
                    data.get("location_id"),
                    target,
                    data.get("expected_revision"),
                    (
                        Jsonb(
                            canonical["lines"],
                            dumps=lambda value: dumps(value, cls=DjangoJSONEncoder),
                        )
                        if "lines" in canonical
                        else None
                    ),
                    settings.INVENTORY_LOCK_WAIT_MS,
                ],
            )
            operation_id, created = cursor.fetchone()
            return m.Operation.objects.get(pk=operation_id), created
    except DatabaseError as error:
        state = getattr(error.__cause__, "sqlstate", None)
        if state in {"23503", "23505", "23514", "55P03"}:
            raise InventoryConflict from None
        if state == "42501":
            raise PermissionDenied from None
        if state == "P0002":
            raise Http404 from None
        raise

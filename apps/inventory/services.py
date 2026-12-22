from hashlib import sha256
from json import dumps
from uuid import UUID

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from apps.catalog.models import Product, ProductVariant
from apps.catalog.selectors import public_products
from apps.catalog.services.catalog import lock_catalog_writes
from apps.food_profiles.models import VariantLabel
from apps.staff.models import StaffIdentity, StaffSession
from apps.staff.services.identity import lock_active_staff_session

from . import models as m

OWNER = StaffIdentity.Role.OWNER
MANAGER = StaffIdentity.Role.MANAGER
OPERATOR = StaffIdentity.Role.OPERATOR
AUDITOR = StaffIdentity.Role.AUDITOR
OPERATORS = {OWNER, MANAGER, OPERATOR}
OWNER_COMMANDS = {
    "location_create",
    "location_update",
    "grant",
    "verify",
    "adjust_in",
    "adjust_out",
    "write_off",
    "release_batch",
    "release_hold",
}
POSTINGS = {
    "receive",
    "adjust_in",
    "adjust_out",
    "transfer",
    "hold",
    "release_hold",
    "write_off",
    "quarantine",
    "release_batch",
}
METADATA = {
    "label_id",
    "manufactured_on",
    "packed_on",
    "marked_date",
    "date_kind",
    "expiry_at",
    "date_policy_reference",
    "provenance_reference",
}


class InventoryConflict(APIException):
    status_code = 409
    default_detail = "The inventory operation conflicts with current records."


def locations_for(actor):
    if actor.role == OWNER:
        return m.Location.objects.all()
    return m.Location.objects.filter(locationgrant__staff=actor)


def operations_for(actor):
    rows = m.Operation.objects.all()
    if actor.role == OWNER:
        return rows
    scopes = locations_for(actor)
    return rows.filter(location__in=scopes).filter(
        Exists(scopes.filter(pk=OuterRef("destination_id")))
        | Q(destination__isnull=True)
    )


def batches_for(actor):
    scopes = locations_for(actor)
    return m.Batch.objects.filter(
        Exists(
            m.Balance.objects.filter(
                receipt__batch_id=OuterRef("pk"), location__in=scopes
            )
        )
        | Exists(
            m.Operation.objects.filter(
                batch_id=OuterRef("pk"), location__in=scopes, kind="batch_create"
            )
        )
    )


def eligible(balance: m.Balance) -> bool:
    batch = balance.receipt.batch
    mode = (
        settings.CATALOG_SYNTHETIC_PUBLICATION
        if batch.synthetic
        else settings.INVENTORY_COMMERCIAL_RELEASE
    )
    available = (
        mode
        and balance.location.active
        and not batch.quarantined
        and batch.label_id is not None
        and batch.expiry_at is not None
        and batch.expiry_at > timezone.now()
        and balance.location.storage_policy_reference != ""
        and batch.provenance_reference != ""
        and batch.date_policy_reference != ""
        and public_products()
        .filter(
            pk=batch.variant.product_id, food_profile_version_id=batch.label.version_id
        )
        .exists()
        and batch.variant.archived_at is None
    )
    if not available:
        return False
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT NOT public.recall_blocked(%s,%s,%s)",
            [batch.pk, balance.receipt_id, balance.location_id],
        )
        return cursor.fetchone()[0]


def check_revision(record, expected):
    if record.revision != expected:
        raise InventoryConflict


def lock_locations(actor, ids):
    ids = set(ids)
    rows = list(
        m.Location.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    )
    if len(rows) != len(ids) or locations_for(actor).filter(pk__in=ids).count() != len(
        ids
    ):
        raise Http404
    return {row.pk: row for row in rows}


def validate_provenance(batch):
    if (
        batch.manufactured_on
        and batch.packed_on
        and batch.manufactured_on > batch.packed_on
    ):
        raise ValidationError({"packed_on": "Packing cannot precede manufacture."})
    if (
        batch.label_id
        and not VariantLabel.objects.filter(
            pk=batch.label_id,
            variant_id=batch.variant_id,
            version__synthetic=batch.synthetic,
            version__state__in=["approved", "superseded", "revoked"],
        ).exists()
    ):
        raise ValidationError(
            {"label_id": "Use a reviewed label of this exact SKU and environment."}
        )
    if batch.expiry_at and (not batch.marked_date or not batch.date_policy_reference):
        raise ValidationError(
            {
                "expiry_at": "Supply the actual date mark and approved interpretation reference."
            }
        )


def edit_location(actor, kind, data):
    if kind == "location_create":
        return m.Location.objects.create(**data), None
    location = lock_locations(actor, [data.pop("location_id")]).popitem()[1]
    check_revision(location, data.pop("expected_revision"))
    if kind == "grant":
        staff = get_object_or_404(
            StaffIdentity, pk=data["staff_id"], role__in=[MANAGER, OPERATOR, AUDITOR]
        )
        if data["granted"]:
            m.LocationGrant.objects.get_or_create(location=location, staff=staff)
        else:
            m.LocationGrant.objects.filter(location=location, staff=staff).delete()
        reason = str(staff.pk)
    else:
        changes_storage = any(
            field in data and data[field] != getattr(location, field)
            for field in ("storage_policy_reference", "timezone")
        )
        if (
            changes_storage or data.get("active") is False
        ) and m.Balance.objects.filter(location=location, physical__gt=0).exists():
            raise InventoryConflict
        for field, value in data.items():
            setattr(location, field, value)
        reason = None
    location.revision += 1
    location.save()
    return location, reason


def edit_batch(actor, kind, data, location):
    if kind == "batch_create":
        variant = get_object_or_404(ProductVariant, pk=data.pop("variant_id"))
        if data.get("synthetic") and not settings.CATALOG_SYNTHETIC_PUBLICATION:
            raise PermissionDenied
        batch = m.Batch(
            variant=variant, lot_key=data["original_lot_code"].strip(), **data
        )
        validate_provenance(batch)
        batch.save()
        return batch
    batch = get_object_or_404(
        m.Batch.objects.select_for_update(), pk=data.pop("batch_id")
    )
    check_revision(batch, data.pop("expected_revision"))
    if not batches_for(actor).filter(pk=batch.pk).exists():
        raise Http404
    for field, value in data.items():
        if field not in METADATA or (getattr(batch, field) not in (None, "", value)):
            raise InventoryConflict
        setattr(batch, field, value)
    validate_provenance(batch)
    batch.revision += 1
    batch.save(update_fields=[*data, "revision"])
    return batch


def post(actor, kind, location, data, common):
    batch_id = data.pop("batch_id")
    variant_id = get_object_or_404(m.Batch, pk=batch_id).variant_id
    destination_id = data.pop("destination_id", None)
    for location_id in sorted(
        {location.pk, *([destination_id] if destination_id else [])}
    ):
        m.Scope.objects.get_or_create(location_id=location_id, variant_id=variant_id)
        m.Scope.objects.select_for_update().get(
            location_id=location_id, variant_id=variant_id
        )
    batch = get_object_or_404(m.Batch.objects.select_for_update(), pk=batch_id)
    if actor.role != OWNER and not batches_for(actor).filter(pk=batch.pk).exists():
        raise Http404
    check_revision(batch, data.pop("expected_revision"))
    release = kind in {"release_batch", "release_hold"}
    if release and (not batch.synthetic or not settings.CATALOG_SYNTHETIC_PUBLICATION):
        raise PermissionDenied
    if release and (
        not batch.label_id
        or not public_products()
        .filter(
            pk=batch.variant.product_id,
            food_profile_version_id=batch.label.version_id,
        )
        .exists()
    ):
        raise InventoryConflict
    if (
        data.get("correction_of_id")
        and not operations_for(actor)
        .filter(pk=data["correction_of_id"], batch=batch)
        .exists()
    ):
        raise Http404
    if kind in {"receive", "adjust_in"}:
        receipt = m.Receipt.objects.create(
            batch=batch,
            location=location,
            received_by=actor,
            quantity=data["quantity"],
            source_document=data.pop("source_document"),
            source_line=data.pop("source_line"),
        )
        data["receipt_id"] = receipt.pk
    elif kind not in {"quarantine", "release_batch"}:
        balance = get_object_or_404(
            m.Balance,
            receipt_id=data["receipt_id"],
            receipt__batch=batch,
            location=location,
        )
        check_revision(balance, data.pop("expected_balance_revision"))
    operation = m.Operation.objects.create(
        actor=actor,
        kind=kind,
        batch=batch,
        location=location,
        destination_id=destination_id,
        **common,
        **data,
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.inventory_apply_posting(%s)", [operation.pk])
    return operation


def execute(
    session: StaffSession, kind: str, key: str, values: dict
) -> tuple[m.Operation, bool]:
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    [f"{settings.INVENTORY_LOCK_WAIT_MS}ms"],
                )
            return execute_locked(session, kind, key, values)
    except DatabaseError as error:
        if getattr(error.__cause__, "sqlstate", None) in {
            "23514",
            "23505",
            "23503",
            "55P03",
        }:
            raise InventoryConflict from None
        raise


def execute_locked(session, kind, key, values):
    actor = lock_active_staff_session(session)
    if actor.role not in OPERATORS or (kind in OWNER_COMMANDS and actor.role != OWNER):
        raise PermissionDenied
    if kind == "transfer" and actor.role not in {OWNER, MANAGER}:
        raise PermissionDenied
    encoded = dumps(
        [kind, values], cls=DjangoJSONEncoder, sort_keys=True, separators=(",", ":")
    )
    digest = sha256(encoded.encode()).hexdigest()
    existing = m.Operation.objects.filter(actor=actor, key=key).first()
    if existing:
        if existing.request_hash != digest:
            raise InventoryConflict
        if not operations_for(actor).filter(pk=existing.pk).exists():
            raise Http404
        return existing, False
    lock_catalog_writes()
    data = values.copy()
    common = {"key": key, "request_hash": digest, "reason": data.pop("reason")}
    if kind.startswith("location_") or kind == "grant":
        location, subject = edit_location(actor, kind, data)
        operation = m.Operation.objects.create(
            actor=actor,
            kind=kind,
            location=location,
            evidence_reference=subject or "",
            **common,
        )
        return operation, True
    if kind == "batch_create":
        variant = get_object_or_404(ProductVariant, pk=data["variant_id"])
        Product.objects.select_for_update().get(pk=variant.product_id)
    else:
        batches = m.Batch.objects.all() if actor.role == OWNER else batches_for(actor)
        batch_product = get_object_or_404(
            batches.select_related("variant"), pk=data["batch_id"]
        ).variant.product_id
        Product.objects.select_for_update().get(pk=batch_product)
    ids = [data["location_id"]]
    if data.get("destination_id"):
        ids.append(data["destination_id"])
    location = lock_locations(actor, ids)[data.pop("location_id")]
    if not location.active:
        raise InventoryConflict
    if kind in POSTINGS:
        return post(actor, kind, location, data, common), True
    batch = edit_batch(actor, kind, data, location)
    operation = m.Operation.objects.create(
        actor=actor, kind=kind, batch=batch, location=location, **common
    )
    return operation, True


def reconciliation(location_id: UUID):
    # One statement provides a consistent balance/ledger snapshot.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH replay AS (
                SELECT m.*, row_number() OVER journal AS expected_sequence,
                    sum(physical_delta) OVER journal AS replay_physical,
                    sum(held_delta) OVER journal AS replay_held,
                    sum(reserved_delta) OVER journal AS replay_reserved
                FROM inventory_movement m JOIN inventory_balance b ON b.id = m.balance_id
                WHERE b.location_id = %s
                WINDOW journal AS (PARTITION BY m.balance_id ORDER BY m.sequence)
            ), outstanding AS (
                SELECT a.balance_id, sum(a.quantity) AS units FROM inventory_allocation a
                JOIN inventory_reservationline rl ON rl.id = a.line_id
                JOIN inventory_reservation res ON res.id = rl.reservation_id
                JOIN inventory_balance b ON b.id = a.balance_id
                WHERE res.state = 'active' AND b.location_id = %s GROUP BY a.balance_id
            )
            SELECT b.id, b.receipt_id, b.physical, b.held,
                   COALESCE(sum(m.physical_delta), 0), COALESCE(sum(m.held_delta), 0),
                   b.reserved, COALESCE(sum(m.reserved_delta), 0), COALESCE(o.units, 0),
                   b.revision, count(m.id),
                   COALESCE(bool_and(m.sequence = m.expected_sequence
                       AND m.physical_after = m.replay_physical AND m.held_after = m.replay_held
                       AND m.reserved_after = m.replay_reserved), true)
            FROM inventory_balance b LEFT JOIN replay m ON m.balance_id = b.id
            LEFT JOIN outstanding o ON o.balance_id = b.id
            WHERE b.location_id = %s GROUP BY b.id, o.units
            HAVING b.physical <> COALESCE(sum(m.physical_delta), 0)
                OR b.held <> COALESCE(sum(m.held_delta), 0) OR b.revision <> count(m.id)
                OR b.reserved <> COALESCE(sum(m.reserved_delta), 0)
                OR b.reserved <> COALESCE(o.units, 0)
                OR NOT COALESCE(bool_and(m.sequence = m.expected_sequence
                    AND m.physical_after = m.replay_physical AND m.held_after = m.replay_held
                    AND m.reserved_after = m.replay_reserved), true)
            ORDER BY b.id
        """,
            [location_id, location_id, location_id],
        )
        return [
            dict(
                zip(
                    (
                        "balance_id",
                        "receipt_id",
                        "physical",
                        "held",
                        "ledger_physical",
                        "ledger_held",
                        "reserved",
                        "ledger_reserved",
                        "allocated_reserved",
                        "revision",
                        "entries",
                        "ledger_consistent",
                    ),
                    row,
                    strict=True,
                )
            )
            for row in cursor.fetchall()
        ]

from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404
from django.urls import path
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError

from apps.catalog.views import (
    CSRF,
    StaffView,
    envelope_schema,
    page,
    payload,
    validated,
)
from common.api.schemas import ErrorEnvelope

from . import models as m
from . import serializers as fields
from . import services

TAG = "staff-inventory"
IDEMPOTENCY = OpenApiParameter(
    "Idempotency-Key", str, OpenApiParameter.HEADER, required=True
)


def commands(kind, serializer, summary):
    class CommandView(StaffView):
        read_roles = services.OPERATORS
        write_roles = (
            {services.OWNER}
            if kind in services.OWNER_COMMANDS
            else (
                {services.OWNER, services.MANAGER}
                if kind == "transfer"
                else services.OPERATORS
            )
        )

        @extend_schema(
            operation_id="inventory_" + kind,
            tags=[TAG],
            summary=summary,
            description="Supply the current revision fields where specified. Retry with the same key and payload to replay the original result. Conflicting revisions, quantities, or payloads return 409.",
            request=serializer,
            parameters=[CSRF, IDEMPOTENCY],
            responses={
                200: envelope_schema(fields.OperationData, False),
                201: envelope_schema(fields.OperationData, False),
                **{code: ErrorEnvelope for code in (400, 403, 404, 406, 409, 415, 500)},
            },
        )
        def post(self, request):
            key = request.headers.get("Idempotency-Key", "").strip()
            if (
                not key
                or len(key) > 100
                or any(ord(character) < 33 or ord(character) > 126 for character in key)
            ):
                raise ValidationError(
                    {
                        "Idempotency-Key": "Supply a visible ASCII key of 1 to 100 characters."
                    }
                )
            row, created = services.execute(
                request.auth, kind, key, validated(serializer, request.data)
            )
            return payload(fields.OperationData, row, code=201 if created else 200)

    return CommandView.as_view()


def location_rows(actor):
    return services.locations_for(actor)


def balance_rows(actor):
    return m.Balance.objects.filter(location__in=location_rows(actor)).select_related(
        "receipt__batch__variant", "receipt__batch__label", "location"
    )


def receipt_rows(actor):
    return m.Receipt.objects.filter(location__in=location_rows(actor))


def movement_rows(actor):
    return m.Movement.objects.filter(
        balance__location__in=location_rows(actor),
        operation__in=services.operations_for(actor),
    ).select_related("balance")


def quality_rows(actor):
    return services.operations_for(actor).filter(
        kind__in=["hold", "quarantine", "release_hold", "release_batch", "verify"]
    )


def grant_rows(actor):
    return m.LocationGrant.objects.filter(location__in=location_rows(actor))


def batch_scope(rows, actor, location):
    return rows.filter(
        Exists(
            m.Balance.objects.filter(
                receipt__batch_id=OuterRef("pk"), location=location
            )
        )
        | Exists(
            m.Operation.objects.filter(
                batch_id=OuterRef("pk"), location=location, kind="batch_create"
            )
        )
    )


def listings(
    name, serializer, accessor, filters, *, audit=False, owner=False, detail=True
):
    roles = (
        {services.OWNER, services.AUDITOR}
        if audit
        else {services.OWNER} if owner else services.OPERATORS
    )

    class InventoryList(StaffView):
        read_roles = roles

        @extend_schema(
            operation_id=f"inventory_list_{name}",
            tags=[TAG],
            summary=f"List inventory {name}",
            description="Page records within the signed-in staff member's location scope.",
            parameters=[fields.InventoryQuery],
            responses={
                200: envelope_schema(serializer, True),
                **{code: ErrorEnvelope for code in (400, 403, 404, 500)},
            },
        )
        def get(self, request):
            params = validated(fields.InventoryQuery, request.query_params)
            params.pop("page", None)
            rows = accessor(request.user)
            if "location_id" in params:
                get_object_or_404(location_rows(request.user), pk=params["location_id"])
            for field, value in params.items():
                if field not in filters:
                    raise ValidationError(
                        {field: "This filter is unavailable for this resource."}
                    )
                lookup = filters[field]
                rows = (
                    batch_scope(rows, request.user, value)
                    if lookup is None
                    else rows.filter(**{lookup: value})
                )
            return page(request, rows.order_by("pk"), serializer)

    class InventoryDetail(StaffView):
        read_roles = roles

        @extend_schema(
            operation_id=f"inventory_get_{name}",
            tags=[TAG],
            summary=f"Get an inventory {name} record",
            responses={
                200: envelope_schema(serializer, False),
                **{code: ErrorEnvelope for code in (403, 404, 500)},
            },
        )
        def get(self, request, record_id):
            return payload(
                serializer, get_object_or_404(accessor(request.user), pk=record_id)
            )

    routes = [path(name + "/", InventoryList.as_view(), name=name)]
    if detail:
        key = "int" if name in {"balances", "grants"} else "uuid"
        routes.append(
            path(
                name + f"/<{key}:record_id>/",
                InventoryDetail.as_view(),
                name=name + "-detail",
            )
        )
    return routes


class Reconciliation(StaffView):
    read_roles = {services.OWNER, services.MANAGER, services.AUDITOR}

    @extend_schema(
        tags=[TAG],
        operation_id="inventory_reconciliation",
        summary="List stock reconciliation discrepancies",
        description="Compare current balances to committed movement totals in one database snapshot.",
        parameters=[fields.ReconcileQuery],
        responses={
            200: envelope_schema(fields.ReconciliationRow, True),
            **{code: ErrorEnvelope for code in (400, 403, 404, 500)},
        },
    )
    def get(self, request):
        params = validated(fields.ReconcileQuery, request.query_params)
        location = get_object_or_404(
            location_rows(request.user), pk=params["location_id"]
        )
        return page(
            request, services.reconciliation(location.pk), fields.ReconciliationRow
        )


urlpatterns = [
    *listings("locations", fields.LocationData, location_rows, {"location_id": "pk"}),
    *listings(
        "grants",
        fields.GrantData,
        grant_rows,
        {"location_id": "location_id"},
        owner=True,
        detail=False,
    ),
    *listings(
        "batches",
        fields.BatchData,
        services.batches_for,
        {"location_id": None, "variant_id": "variant_id", "batch_id": "pk"},
    ),
    *listings(
        "receipts",
        fields.ReceiptData,
        receipt_rows,
        {
            "location_id": "location_id",
            "batch_id": "batch_id",
            "variant_id": "batch__variant_id",
        },
    ),
    *listings(
        "balances",
        fields.BalanceData,
        balance_rows,
        {
            "location_id": "location_id",
            "batch_id": "receipt__batch_id",
            "variant_id": "receipt__batch__variant_id",
        },
    ),
    *listings(
        "movements",
        fields.MovementData,
        movement_rows,
        {
            "location_id": "balance__location_id",
            "batch_id": "balance__receipt__batch_id",
            "variant_id": "balance__receipt__batch__variant_id",
        },
    ),
    *listings(
        "operations",
        fields.OperationData,
        services.operations_for,
        {
            "location_id": "location_id",
            "batch_id": "batch_id",
            "variant_id": "batch__variant_id",
        },
    ),
    *listings(
        "quality-events",
        fields.OperationData,
        quality_rows,
        {"location_id": "location_id", "batch_id": "batch_id"},
        detail=False,
    ),
    *listings(
        "audit",
        fields.AuditData,
        services.operations_for,
        {"location_id": "location_id", "batch_id": "batch_id"},
        audit=True,
        detail=False,
    ),
    path("reconciliation/", Reconciliation.as_view(), name="reconciliation"),
]

COMMANDS = (
    (
        "locations/create",
        "location_create",
        fields.CreateLocation,
        "Create a storage location",
    ),
    (
        "locations/change",
        "location_update",
        fields.ChangeLocation,
        "Change or deactivate a storage location",
    ),
    ("grants/change", "grant", fields.ChangeGrant, "Change a staff location grant"),
    (
        "batches/create",
        "batch_create",
        fields.CreateBatch,
        "Register a quarantined batch",
    ),
    (
        "batches/verify",
        "verify",
        fields.VerifyBatch,
        "Record verified batch provenance",
    ),
    (
        "receipts/post",
        "receive",
        fields.ReceiptCommand,
        "Receive a lot into a separate held receipt",
    ),
    (
        "adjustments/increase",
        "adjust_in",
        fields.IncreaseCommand,
        "Post a positive adjustment into a held receipt",
    ),
    (
        "adjustments/decrease",
        "adjust_out",
        fields.RemovalCommand,
        "Post a negative adjustment",
    ),
    ("write-offs", "write_off", fields.RemovalCommand, "Write off physical units"),
    (
        "transfers",
        "transfer",
        fields.TransferCommand,
        "Transfer units between two authorized locations",
    ),
    (
        "batches/quarantine",
        "quarantine",
        fields.BatchCommand,
        "Quarantine an entire batch",
    ),
    (
        "batches/release",
        "release_batch",
        fields.BatchReleaseCommand,
        "Release batch-wide quarantine",
    ),
    (
        "balances/hold",
        "hold",
        fields.BalanceCommand,
        "Hold units of a specific receipt",
    ),
    (
        "balances/release-hold",
        "release_hold",
        fields.HoldReleaseCommand,
        "Release held units of a specific receipt",
    ),
)
urlpatterns += [
    path(route + "/", commands(kind, serializer, summary), name=kind)
    for route, kind, serializer, summary in COMMANDS
]

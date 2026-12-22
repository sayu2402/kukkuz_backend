from hashlib import sha256
from json import dumps

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import path
from drf_spectacular.utils import extend_schema
from psycopg.types.json import Jsonb
from rest_framework import serializers as s
from rest_framework.exceptions import PermissionDenied

from apps.catalog.views import (
    CSRF,
    StaffView,
    envelope_schema,
    page,
    payload,
    validated,
)
from apps.inventory.models import Movement
from apps.inventory.serializers import (
    IDEMPOTENCY,
    Input,
    MovementData,
    ReconciliationRow,
    idempotency_key,
)
from apps.inventory.services import (
    AUDITOR,
    MANAGER,
    OWNER,
    InventoryConflict,
    locations_for,
    operations_for,
    reconciliation,
)
from apps.staff.services.identity import lock_active_staff_session
from common.api.schemas import ErrorEnvelope

from .models import Event, Impact, Incident, Rule


class Scope(Input):
    product_id = s.UUIDField(required=False)
    variant_id = s.UUIDField(required=False)
    batch_id = s.UUIDField(required=False)
    version_id = s.UUIDField(required=False)
    receipt_id = s.UUIDField(required=False)
    location_id = s.UUIDField(required=False)


class Command(Input):
    expected_revision = s.IntegerField(min_value=0)
    reason = s.CharField(max_length=250)


class Create(Command):
    reference = s.SlugField(max_length=64)


class Rules(Command):
    rules = Scope(many=True, allow_empty=False, max_length=50)
    confirm_broad = s.BooleanField(default=False)


class RecallEvidence(Command):
    evidence = s.CharField(max_length=300)


class Narrow(RecallEvidence):
    rule_id = s.UUIDField()


class Release(Narrow):
    balance_id = s.IntegerField(min_value=1)


class ControlledTransfer(Release):
    destination_id = s.UUIDField()
    quantity = s.IntegerField(min_value=1, max_value=1000000)


class Disposition(RecallEvidence):
    posting_id = s.UUIDField(required=False)


class IncidentData(s.ModelSerializer):
    class Meta:
        model = Incident
        fields = ("id", "reference", "state", "revision", "created_at")


class EventData(s.ModelSerializer):
    class Meta:
        model = Event
        fields = (
            "id",
            "incident_id",
            "revision",
            "action",
            "created_at",
            "posting_id",
            "rule_id",
        )


class ImpactData(s.Serializer):
    id = s.IntegerField()
    restriction_id = s.UUIDField()
    balance_id = s.IntegerField()
    receipt_id = s.UUIDField(source="balance.receipt_id")
    batch_id = s.UUIDField(source="balance.receipt.batch_id")
    variant_id = s.UUIDField(source="balance.receipt.batch.variant_id")
    lot_code = s.CharField(source="balance.receipt.batch.original_lot_code")
    version_id = s.UUIDField(
        source="balance.receipt.batch.label.version_id", allow_null=True
    )
    location_id = s.UUIDField(source="balance.location_id")
    physical_at_match = s.IntegerField()
    physical = s.IntegerField(source="balance.physical")
    held = s.IntegerField(source="balance.held")
    reserved = s.IntegerField(source="balance.reserved")
    released = s.BooleanField(source="released_id")


ERRORS = {code: ErrorEnvelope for code in (400, 403, 404, 406, 409, 415, 500)}


def impacts(actor):
    return Impact.objects.filter(balance__location__in=locations_for(actor))


def incidents(actor):
    if actor.role == OWNER:
        return Incident.objects.all()
    return Incident.objects.filter(
        pk__in=impacts(actor).values("restriction__rule__incident_id")
    )


def post_command(request, action, serializer, target=None):
    if not settings.RECALL_INTERFACE_ENABLED:
        raise PermissionDenied
    key = idempotency_key(request)
    data = validated(serializer, request.data)
    encoded = dumps(data, default=str, sort_keys=True)
    digest = sha256(f"{action}:{target}:{encoded}".encode()).hexdigest()
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT set_config('lock_timeout','1500ms',true)")
            actor = lock_active_staff_session(request.auth)
            if actor.role != OWNER:
                raise PermissionDenied
            cursor.execute(
                "SELECT public.recall_command(%s,%s,%s,%s,%s,%s,%s,%s)",
                [
                    actor.pk,
                    target,
                    action,
                    data["expected_revision"],
                    key,
                    digest,
                    data["reason"],
                    Jsonb(data, dumps=lambda value: dumps(value, default=str)),
                ],
            )
            result = Event.objects.get(pk=cursor.fetchone()[0])
    except DatabaseError as error:
        state = getattr(error.__cause__, "sqlstate", None)
        if state in {"23514", "23503", "23505", "55P03"}:
            raise InventoryConflict from None
        if state == "42501":
            raise PermissionDenied from None
        if state == "P0002":
            raise Http404 from None
        raise
    return payload(EventData, result)


class Incidents(StaffView):
    read_roles = {OWNER, MANAGER, AUDITOR}
    write_roles = {OWNER}

    @extend_schema(
        tags=["recalls"],
        operation_id="recall_incident_list",
        summary="List authorized recall incidents",
        responses={200: envelope_schema(IncidentData, True), **ERRORS},
    )
    def get(self, request):
        return page(
            request, incidents(request.user).order_by("-created_at", "id"), IncidentData
        )

    @extend_schema(
        tags=["recalls"],
        summary="Create a recall investigation",
        request=Create,
        parameters=[CSRF, IDEMPOTENCY],
        responses={200: envelope_schema(EventData, False), **ERRORS},
    )
    def post(self, request):
        return post_command(request, "create", Create)


class Detail(StaffView):
    read_roles = {OWNER, MANAGER, AUDITOR}

    @extend_schema(
        tags=["recalls"],
        operation_id="recall_incident_detail",
        summary="Read an authorized incident",
        responses={200: envelope_schema(IncidentData, False), **ERRORS},
    )
    def get(self, request, incident_id):
        return payload(
            IncidentData, get_object_or_404(incidents(request.user), pk=incident_id)
        )


class Reports(StaffView):
    read_roles = {OWNER, MANAGER, AUDITOR}

    @extend_schema(
        tags=["recalls"],
        summary="Read historical recall impact by receipt and location",
        responses={200: envelope_schema(ImpactData, True), **ERRORS},
    )
    def get(self, request, incident_id):
        get_object_or_404(incidents(request.user), pk=incident_id)
        rows = impacts(request.user).filter(restriction__rule__incident_id=incident_id)
        return page(
            request,
            rows.select_related("balance__receipt__batch__label").order_by("id"),
            ImpactData,
        )


class Audit(StaffView):
    read_roles = {OWNER}

    @extend_schema(
        tags=["recalls"],
        summary="Read owner-authorized recall audit history",
        responses={200: envelope_schema(EventData, True), **ERRORS},
    )
    def get(self, request, incident_id):
        get_object_or_404(incidents(request.user), pk=incident_id)
        return page(
            request,
            Event.objects.filter(incident_id=incident_id).order_by("revision"),
            EventData,
        )


class ScopeData(s.ModelSerializer):
    retired_id = s.UUIDField(source="restriction.retired_id", allow_null=True)

    class Meta:
        model = Rule
        fields = (
            "id",
            "revision",
            "product_id",
            "variant_id",
            "batch_id",
            "version_id",
            "receipt_id",
            "location_id",
            "retired_id",
        )


class Scopes(StaffView):
    read_roles = {OWNER}

    @extend_schema(
        tags=["recalls"],
        summary="Read exact incident scope rules and retirement events",
        responses={200: envelope_schema(ScopeData, True), **ERRORS},
    )
    def get(self, request, incident_id):
        get_object_or_404(incidents(request.user), pk=incident_id)
        return page(
            request,
            Rule.objects.filter(incident_id=incident_id)
            .select_related("restriction")
            .order_by("revision", "id"),
            ScopeData,
        )


class Traceability(StaffView):
    read_roles = {OWNER, MANAGER, AUDITOR}

    @extend_schema(
        tags=["recalls"],
        summary="Trace affected inventory movements, including historical consumption",
        responses={200: envelope_schema(MovementData, True), **ERRORS},
    )
    def get(self, request, incident_id):
        get_object_or_404(incidents(request.user), pk=incident_id)
        balances = impacts(request.user).filter(
            restriction__rule__incident_id=incident_id
        )
        rows = (
            Movement.objects.filter(
                balance_id__in=balances.values("balance_id"),
                operation__in=operations_for(request.user),
            )
            .select_related("balance")
            .order_by("created_at", "id")
        )
        return page(request, rows, MovementData)


class Reconcile(StaffView):
    read_roles = {OWNER, MANAGER, AUDITOR}

    @extend_schema(
        tags=["recalls"],
        summary="Read ledger discrepancies for an affected authorized location",
        responses={200: envelope_schema(ReconciliationRow, True), **ERRORS},
    )
    def get(self, request, incident_id, location_id):
        get_object_or_404(incidents(request.user), pk=incident_id)
        affected = impacts(request.user).filter(
            restriction__rule__incident_id=incident_id, balance__location_id=location_id
        )
        if not affected.exists():
            raise Http404
        ids = set(affected.values_list("balance_id", flat=True))
        return page(
            request,
            [row for row in reconciliation(location_id) if row["balance_id"] in ids],
            ReconciliationRow,
        )


def transition(action, serializer):
    class Transition(StaffView):
        write_roles = {OWNER}

        @extend_schema(
            operation_id="recall_" + action,
            tags=["recalls"],
            summary=action.capitalize() + " recall incident",
            description="Owner only. Uses the expected incident revision and a stable idempotency key. Qualified review applies to narrowing, review and containment release.",
            parameters=[CSRF, IDEMPOTENCY],
            request=serializer,
            responses={200: envelope_schema(EventData, False), **ERRORS},
        )
        def post(self, request, incident_id):
            return post_command(request, action, serializer, incident_id)

    return Transition.as_view()


urlpatterns = [
    path("", Incidents.as_view()),
    path("<uuid:incident_id>/", Detail.as_view()),
    path("<uuid:incident_id>/impact/", Reports.as_view()),
    path("<uuid:incident_id>/audit/", Audit.as_view()),
    path("<uuid:incident_id>/scope/", Scopes.as_view()),
    path("<uuid:incident_id>/traceability/", Traceability.as_view()),
    path("<uuid:incident_id>/reconciliation/<uuid:location_id>/", Reconcile.as_view()),
    *[
        path(f"<uuid:incident_id>/{action}/", transition(action, serializer))
        for action, serializer in (
            ("investigate", RecallEvidence),
            ("activate", Rules),
            ("expand", Rules),
            ("narrow", Narrow),
            ("assess", Command),
            ("disposition", Disposition),
            ("review", RecallEvidence),
            ("close", Command),
            ("release", Release),
            ("controlled_transfer", ControlledTransfer),
        )
    ],
]

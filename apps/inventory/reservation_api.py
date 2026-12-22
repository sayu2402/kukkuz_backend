from django.shortcuts import get_object_or_404
from django.urls import path
from drf_spectacular.utils import extend_schema
from rest_framework import serializers as s

from apps.catalog.views import (
    CSRF,
    StaffView,
    envelope_schema,
    page,
    payload,
    validated,
)
from common.api.schemas import ErrorEnvelope

from .models import Reservation
from .reservations import command, reservation_rows
from .serializers import IDEMPOTENCY, Input, Reason, idempotency_key
from .services import AUDITOR, MANAGER, OWNER, locations_for

TAG = "staff-inventory"
ERRORS = {code: ErrorEnvelope for code in (400, 403, 404, 406, 409, 415, 500)}


class LineInput(Input):
    variant_id = s.UUIDField()
    quantity = s.IntegerField(min_value=1, max_value=1000000)


class CreateInput(Reason):
    location_id = s.UUIDField()
    lines = LineInput(many=True, allow_empty=False, max_length=100)


class TransitionInput(Reason):
    expected_revision = s.IntegerField(min_value=1)


class ReservationQuery(Input):
    location_id = s.UUIDField(required=False)
    state = s.ChoiceField(Reservation.State.choices, required=False)
    page = s.IntegerField(min_value=1, required=False)


class AllocationData(s.Serializer):
    id = s.UUIDField()
    balance_id = s.IntegerField()
    version_id = s.UUIDField()
    quantity = s.IntegerField()
    rank = s.IntegerField()
    expiry_cutoff = s.DateTimeField()


class LineData(s.Serializer):
    variant_id = s.UUIDField()
    quantity = s.IntegerField()
    allocations = AllocationData(many=True)


class ReservationData(s.ModelSerializer):
    effective_state = s.ChoiceField(Reservation.State.choices)
    state = s.ChoiceField(
        Reservation.State.choices,
        help_text="Persisted state. Use effective_state to determine current usability.",
    )

    class Meta:
        model = Reservation
        fields = (
            "id",
            "location_id",
            "state",
            "effective_state",
            "revision",
            "created_at",
            "expires_at",
            "hard_expires_at",
            "extension_count",
            "terminal_at",
        )


class ReservationDetail(ReservationData):
    lines = LineData(many=True)

    class Meta(ReservationData.Meta):
        fields = (*ReservationData.Meta.fields, "lines")


class CommandResult(s.Serializer):
    id = s.UUIDField()
    reservation_id = s.UUIDField()
    kind = s.CharField()


def command_response(request, action, serializer, target=None):
    operation, created = command(
        request.auth,
        action,
        idempotency_key(request),
        validated(serializer, request.data),
        target,
    )
    return payload(
        CommandResult, operation, code=201 if action == "reserve" and created else 200
    )


def filtered_rows(request):
    query = validated(ReservationQuery, request.query_params)
    rows = reservation_rows(request.user)
    if "location_id" in query:
        location = get_object_or_404(
            locations_for(request.user), pk=query["location_id"]
        )
        rows = rows.filter(location=location)
    if "state" in query:
        rows = rows.filter(effective_state=query["state"])
    return rows.order_by("expires_at", "id")


class Reservations(StaffView):
    read_roles = write_roles = {OWNER, MANAGER}

    @extend_schema(
        tags=[TAG],
        operation_id="inventory_reservations_list",
        summary="List scoped stock reservations",
        description="State is persisted. Effective state accounts for expiry and invalidation before cleanup.",
        parameters=[ReservationQuery],
        responses={200: envelope_schema(ReservationData, True), **ERRORS},
    )
    def get(self, request):
        return page(request, filtered_rows(request), ReservationData)

    @extend_schema(
        tags=[TAG],
        operation_id="inventory_reserve_stock",
        summary="Reserve eligible stock by FEFO",
        description="Allocates every line or rolls back the request. A matching retry returns the original operation.",
        parameters=[CSRF, IDEMPOTENCY],
        request=CreateInput,
        responses={
            201: envelope_schema(CommandResult, False),
            200: envelope_schema(CommandResult, False),
            **ERRORS,
        },
    )
    def post(self, request):
        return command_response(request, "reserve", CreateInput)


class Detail(StaffView):
    read_roles = {OWNER, MANAGER}

    @extend_schema(
        tags=[TAG],
        operation_id="inventory_reservation_detail",
        summary="Read a scoped reservation and its allocations",
        responses={200: envelope_schema(ReservationDetail, False), **ERRORS},
    )
    def get(self, request, reservation_id):
        return payload(
            ReservationDetail,
            get_object_or_404(
                reservation_rows(request.user).prefetch_related("lines__allocations"),
                pk=reservation_id,
            ),
        )


class Diagnostics(StaffView):
    read_roles = {OWNER, MANAGER, AUDITOR}

    @extend_schema(
        tags=[TAG],
        operation_id="inventory_reservation_diagnostics",
        summary="List reservations awaiting expiry or invalidation cleanup",
        parameters=[ReservationQuery],
        responses={200: envelope_schema(ReservationData, True), **ERRORS},
    )
    def get(self, request):
        return page(
            request,
            filtered_rows(request).filter(
                state="active",
                effective_state__in=["expired", "invalidated"],
            ),
            ReservationData,
        )


def transition(action):
    class Transition(StaffView):
        write_roles = {OWNER} if action == "consume" else {OWNER, MANAGER}

        @extend_schema(
            tags=[TAG],
            operation_id=f"inventory_reservation_{action}",
            summary=f"{action.capitalize()} a stock reservation",
            description="Requires the current revision. A matching retry returns the original operation. Stale or ineligible state returns 409.",
            parameters=[CSRF, IDEMPOTENCY],
            request=TransitionInput,
            responses={200: envelope_schema(CommandResult, False), **ERRORS},
        )
        def post(self, request, reservation_id):
            return command_response(request, action, TransitionInput, reservation_id)

    return Transition.as_view()


urlpatterns = [
    path("", Reservations.as_view(), name="reservations"),
    path("diagnostics/", Diagnostics.as_view(), name="reservation-diagnostics"),
    path("<uuid:reservation_id>/", Detail.as_view(), name="reservation-detail"),
    *[
        path(
            f"<uuid:reservation_id>/{action}/",
            transition(action),
            name=f"reservation-{action}",
        )
        for action in ("extend", "cancel", "consume")
    ],
]

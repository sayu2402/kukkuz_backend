from django.shortcuts import get_object_or_404
from django.urls import path
from drf_spectacular.utils import extend_schema
from rest_framework import serializers as s
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated

from apps.catalog.views import CSRF, StaffView, envelope_schema, page, validated
from apps.inventory.serializers import IDEMPOTENCY, Input, idempotency_key
from apps.staff.models import StaffIdentity
from common.api.responses import success_response
from common.api.schemas import ErrorEnvelope

from .models import Event, Listing, Market, State
from .services.commands import execute
from .services.eligibility import normalize_pin


class CommandInput(Input):
    expected_revision = s.IntegerField(min_value=0, max_value=2**63 - 1)
    reason = s.CharField(max_length=250)


class MarketInput(CommandInput):
    code = s.SlugField(max_length=24)
    country = s.RegexField(r"^[A-Z]{2}$")
    currency = s.RegexField(r"^[A-Z]{3}$")


class ListingInput(CommandInput):
    market_id = s.UUIDField()
    variant_id = s.UUIDField()


class DestinationInput(Input):
    pin = s.CharField(max_length=12)
    allowed = s.BooleanField()

    def validate_pin(self, value: str) -> str:
        try:
            return normalize_pin(value)
        except ValueError as error:
            raise s.ValidationError(str(error)) from None


class ApprovalInput(CommandInput):
    valid_until = s.DateTimeField()
    evidence_reference = s.CharField(max_length=200)


class MarketPolicyInput(ApprovalInput):
    rules = DestinationInput(many=True, allow_empty=False, max_length=200)

    def validate_rules(self, rules: list) -> list:
        if len({rule["pin"] for rule in rules}) != len(rules):
            raise s.ValidationError("Each PIN code must have exactly one rule.")
        return sorted(rules, key=lambda rule: rule["pin"])


class ListingApprovalInput(ApprovalInput):
    label_id = s.IntegerField(min_value=1, max_value=2**63 - 1)


class RecordData(s.Serializer):
    id = s.UUIDField()
    revision = s.IntegerField()
    state = s.ChoiceField(choices=State.choices)
    approval_id = s.IntegerField(allow_null=True)


class MarketData(RecordData):
    approval_id = s.IntegerField(source="policy_id", allow_null=True)
    code = s.SlugField()
    country = s.CharField()
    currency = s.CharField()


class ListingData(RecordData):
    market_id = s.UUIDField()
    variant_id = s.UUIDField()


class CommerceEventData(s.ModelSerializer):
    actor_id = s.UUIDField()

    class Meta:
        model = Event
        fields = ("id", "actor_id", "action", "subject", "reason", "created_at")


class CommerceView(StaffView):
    permission_classes = [IsAuthenticated]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        allowed = {StaffIdentity.Role.OWNER}
        if request.method in ("GET", "HEAD", "OPTIONS"):
            allowed.add(StaffIdentity.Role.AUDITOR)
        if getattr(request.user, "role", None) not in allowed:
            raise PermissionDenied


def schema(operation, output, *, request=None, paginated=False):
    return extend_schema(
        operation_id=f"staff_commerce_{operation}",
        summary=operation.replace("_", " ").capitalize(),
        description=(
            "Private commerce configuration. Requires an MFA-backed staff session. "
            "Approvals in this checkpoint are synthetic and do not authorize sales."
        ),
        tags=["staff-commerce"],
        request=request,
        parameters=[CSRF, IDEMPOTENCY] if request else [],
        responses={
            200: envelope_schema(output, paginated),
            **{code: ErrorEnvelope for code in (400, 403, 404, 406, 409, 415, 500)},
        },
    )


def collection(resource, model, output, create_input):
    class Collection(CommerceView):
        @schema(f"{resource}_list", output, paginated=True)
        def get(self, request):
            return page(request, model.objects.order_by("id"), output)

        @schema(f"{resource}_create", output, request=create_input)
        def post(self, request):
            values = validated(create_input, request.data)
            result = execute(
                request.auth, resource, "create", None, idempotency_key(request), values
            )
            return success_response(result)

    return Collection.as_view()


def detail(resource, model, output):
    class Detail(CommerceView):
        @schema(f"{resource}_retrieve", output)
        def get(self, request, target):
            return success_response(output(get_object_or_404(model, pk=target)).data)

    return Detail.as_view()


def command(resource, action, output, input_class):
    class Command(CommerceView):
        @schema(f"{resource}_{action}", output, request=input_class)
        def post(self, request, target):
            values = validated(input_class, request.data)
            result = execute(
                request.auth, resource, action, target, idempotency_key(request), values
            )
            return success_response(result)

    return Command.as_view()


class Audit(CommerceView):
    @schema("audit_list", CommerceEventData, paginated=True)
    def get(self, request):
        return page(
            request, Event.objects.order_by("-created_at", "id"), CommerceEventData
        )


urlpatterns = [path("audit/", Audit.as_view(), name="commerce-audit")]
for resource, model, output, create_input, approval_input in (
    ("markets", Market, MarketData, MarketInput, MarketPolicyInput),
    ("listings", Listing, ListingData, ListingInput, ListingApprovalInput),
):
    urlpatterns.extend(
        [
            path(
                f"{resource}/",
                collection(resource, model, output, create_input),
                name=f"commerce-{resource}",
            ),
            path(
                f"{resource}/<uuid:target>/",
                detail(resource, model, output),
                name=f"commerce-{resource}-detail",
            ),
        ]
    )
    for action in ("approve", "activate", "suspend", "revoke", "archive"):
        input_class = approval_input if action == "approve" else CommandInput
        urlpatterns.append(
            path(
                f"{resource}/<uuid:target>/{action}/",
                command(resource, action, output, input_class),
                name=f"commerce-{resource}-{action}",
            )
        )

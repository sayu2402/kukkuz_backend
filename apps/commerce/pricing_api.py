from io import BytesIO

from django.shortcuts import get_object_or_404
from django.urls import path
from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import serializers as s
from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser

from apps.catalog.views import CSRF, envelope_schema, page, validated
from apps.inventory.serializers import Input, idempotency_key
from common.api.responses import success_response
from common.api.schemas import ErrorEnvelope

from .api import CommandInput, CommerceView, schema
from .pricing_models import Offer, OfferSchedule, OfferVersion
from .services.pricing import offer_command, preview
from .services.promotions import MAX_SKUS, MAX_UNITS_PER_SKU, TOTAL_MAX, UNIT_PRICE_MAX


class Money(s.RegexField):
    def __init__(self, *, ceiling=TOTAL_MAX, **kwargs):
        self.ceiling = ceiling
        super().__init__(r"^(0|[1-9][0-9]{0,13})$", **kwargs)

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        value = super().to_internal_value(data)
        if not 1 <= int(value) <= self.ceiling:
            raise s.ValidationError("Amount exceeds the allowed range.")
        return value


class Terms(CommandInput):
    starts_at = s.DateTimeField()
    ends_at = s.DateTimeField()

    def validate(self, attrs):
        if attrs["starts_at"] >= attrs["ends_at"]:
            raise s.ValidationError({"ends_at": "End must follow start."})
        return attrs


class PriceTerms(Terms):
    amount_minor = Money(ceiling=UNIT_PRICE_MAX)


class CreatePrice(PriceTerms):
    listing_id = s.UUIDField()
    currency = s.ChoiceField(choices=["INR"])


SCOPE_KINDS = ["sku", "product", "category"]


class ScopeInput(Input):
    kind = s.ChoiceField(choices=SCOPE_KINDS)
    id = s.UUIDField()


class StrictInteger(s.IntegerField):
    def to_internal_value(self, data):
        if type(data) is not int:
            self.fail("invalid")
        return super().to_internal_value(data)


class PromotionTerms(Terms):
    amount_minor = Money(required=False)
    basis_points = StrictInteger(min_value=1, max_value=10000, required=False)
    cap_minor = Money(required=False)
    minimum_minor = Money(required=False)
    priority = s.IntegerField(min_value=-10000, max_value=10000, default=0)
    whole_market = s.BooleanField(default=False)
    scopes = ScopeInput(many=True, max_length=100, default=list)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if ("amount_minor" in attrs) == ("basis_points" in attrs):
            raise s.ValidationError(
                "Supply exactly one discount amount or basis-point rate."
            )
        if attrs["whole_market"] == bool(attrs["scopes"]):
            raise s.ValidationError("Choose either whole market or explicit scopes.")
        scopes = {(rule["kind"], rule["id"]) for rule in attrs["scopes"]}
        if len(scopes) != len(attrs["scopes"]):
            raise s.ValidationError({"scopes": "Remove duplicate scope selectors."})
        attrs["scopes"] = [
            {"kind": kind, "id": identifier} for kind, identifier in sorted(scopes)
        ]
        return attrs


class CreatePromotion(PromotionTerms):
    market_id = s.UUIDField()
    currency = s.ChoiceField(choices=["INR"])


class Approval(CommandInput):
    evidence_reference = s.CharField(max_length=200)


class Supersede(CommandInput):
    version_id = s.UUIDField()
    cutover = s.DateTimeField()


class Suspend(CommandInput):
    schedule_id = s.IntegerField(min_value=1, max_value=2**63 - 1)


class OfferData(s.Serializer):
    id = s.UUIDField()
    market_id = s.UUIDField()
    listing_id = s.UUIDField(allow_null=True)
    currency = s.CharField()
    revision = s.IntegerField()
    archived = s.BooleanField()
    kind = s.CharField()


class OfferCommandData(OfferData):
    version_id = s.UUIDField(allow_null=True)
    previous_schedule_id = s.IntegerField(allow_null=True)
    effective_start = s.DateTimeField(allow_null=True)


class OfferHistoryData(s.ModelSerializer):
    amount_minor = s.CharField(allow_null=True)
    cap_minor = s.CharField(allow_null=True)
    minimum_minor = s.CharField(allow_null=True)
    scopes = s.SerializerMethodField()

    class Meta:
        model = OfferVersion
        fields = (
            "id",
            "number",
            "starts_at",
            "ends_at",
            "amount_minor",
            "basis_points",
            "cap_minor",
            "minimum_minor",
            "priority",
            "whole_market",
            "scopes",
            "created_at",
        )

    @extend_schema_field(ScopeInput(many=True))
    def get_scopes(self, version) -> list[dict]:
        return [
            (
                {"kind": "product", "id": scope.product_id}
                if scope.product_id
                else (
                    {"kind": "category", "id": scope.category_id}
                    if scope.category_id
                    else {"kind": "sku", "id": scope.sku_id}
                )
            )
            for scope in version.promotionscope_set.all()
        ]


class OfferScheduleData(s.ModelSerializer):
    version_id = s.UUIDField(source="approval.version_id")
    starts_at = s.DateTimeField(source="period.lower")
    ends_at = s.DateTimeField(source="period.upper")

    class Meta:
        model = OfferSchedule
        fields = ("id", "version_id", "starts_at", "ends_at", "cancelled")


class PreviewLine(Input):
    sku_id = s.UUIDField()
    quantity = StrictInteger(min_value=1, max_value=MAX_UNITS_PER_SKU)


class PreviewInput(Input):
    market_id = s.UUIDField()
    evaluate_at = s.DateTimeField(required=False)
    lines = PreviewLine(many=True, allow_empty=False, max_length=MAX_SKUS)


class PreviewLineData(s.Serializer):
    sku_id = s.UUIDField()
    quantity = s.IntegerField()
    price_version_id = s.UUIDField()
    unit_price_minor = s.CharField()
    subtotal_minor = s.CharField()
    discount_minor = s.CharField()
    net_minor = s.CharField()


class MatchData(ScopeInput):
    kind = s.CharField()
    product_id = s.UUIDField()


class SelectedPromotionData(s.Serializer):
    promotion_id = s.UUIDField()
    version_id = s.UUIDField()
    matches = s.DictField(child=MatchData(many=True))


class PreviewData(s.Serializer):
    calculation_policy = s.CharField()
    evaluated_at = s.DateTimeField()
    currency = s.CharField()
    subtotal_minor = s.CharField()
    discount_minor = s.CharField()
    net_minor = s.CharField()
    promotion = SelectedPromotionData(allow_null=True)
    lines = PreviewLineData(many=True)


class BoundedJSONParser(JSONParser):
    def parse(self, stream, media_type=None, parser_context=None):
        raw = stream.read(65537)
        if len(raw) > 65536:
            raise ParseError("Commerce requests are limited to 64 KiB.")
        return super().parse(BytesIO(raw), media_type, parser_context)


class OfferView(CommerceView):
    parser_classes = [BoundedJSONParser]


class PromotionPreview(OfferView):
    @extend_schema(
        operation_id="staff_commerce_promotion_preview",
        tags=["staff-commerce"],
        summary="Preview synthetic merchandise pricing",
        description="Returns integer minor-unit totals using half-up percentage rounding and largest-remainder allocation. "
        "Category rules follow current catalog membership. A future timestamp evaluates the current approved configuration.",
        request=PreviewInput,
        parameters=[CSRF],
        responses={
            200: envelope_schema(PreviewData, False),
            **{code: ErrorEnvelope for code in (400, 403, 409, 415, 500)},
        },
    )
    def post(self, request):
        result = preview(request.auth, **validated(PreviewInput, request.data))
        promotion = result["promotion"]
        if promotion:
            promotion["matches"] = {
                str(key): value for key, value in promotion["matches"].items()
            }
        return success_response(PreviewData(result).data)


def handlers(kind, create_input):
    class Collection(OfferView):
        @schema(f"{kind}_offers", OfferData, paginated=True)
        def get(self, request):
            return page(
                request, Offer.objects.filter(kind=kind).order_by("id"), OfferData
            )

        @schema(f"{kind}_offer_create", OfferCommandData, request=create_input)
        def post(self, request):
            return success_response(
                offer_command(
                    request.auth,
                    kind,
                    "create",
                    None,
                    idempotency_key(request),
                    validated(create_input, request.data),
                )
            )

    class Detail(OfferView):
        @schema(f"{kind}_offer_detail", OfferData)
        def get(self, request, target):
            return success_response(
                OfferData(get_object_or_404(Offer, pk=target, kind=kind)).data
            )

    class History(OfferView):
        @schema(f"{kind}_offer_history", OfferHistoryData, paginated=True)
        def get(self, request, target):
            root = get_object_or_404(Offer, pk=target, kind=kind)
            query = OfferVersion.objects.filter(offer=root).prefetch_related(
                "promotionscope_set"
            )
            return page(request, query.order_by("-number"), OfferHistoryData)

    class Schedule(OfferView):
        @schema(f"{kind}_offer_schedule", OfferScheduleData, paginated=True)
        def get(self, request, target):
            root = get_object_or_404(Offer, pk=target, kind=kind)
            query = OfferSchedule.objects.filter(offer=root).select_related("approval")
            return page(request, query.order_by("period", "pk"), OfferScheduleData)

    return Collection.as_view(), Detail.as_view(), History.as_view(), Schedule.as_view()


def mutation(kind, action, input_type):
    class Mutation(OfferView):
        @schema(f"{kind}_offer_{action}", OfferCommandData, request=input_type)
        def post(self, request, target, version_id=None):
            values = validated(input_type, request.data)
            if version_id is not None:
                values["version_id"] = version_id
            result = offer_command(
                request.auth, kind, action, target, idempotency_key(request), values
            )
            return success_response(result)

    return Mutation.as_view()


urlpatterns = [path("promotions/preview/", PromotionPreview.as_view())]
for prefix, kind, create_input, terms in (
    ("prices", "price", CreatePrice, PriceTerms),
    ("promotions", "promotion", CreatePromotion, PromotionTerms),
):
    collection, detail, history, schedule = handlers(kind, create_input)
    root = f"{prefix}/<uuid:target>/"
    urlpatterns += [
        path(f"{prefix}/", collection),
        path(root, detail),
        path(root + "history/", history),
        path(root + "schedule/", schedule),
        path(root + "versions/", mutation(kind, "version", terms)),
    ]
    for action, input_type in (
        ("submit", CommandInput),
        ("approve", Approval),
        ("publish", CommandInput),
    ):
        urlpatterns.append(
            path(
                root + f"versions/<uuid:version_id>/{action}/",
                mutation(kind, action, input_type),
            )
        )
    for action, input_type in (
        ("suspend", Suspend),
        ("supersede", Supersede),
        ("archive", CommandInput),
    ):
        urlpatterns.append(
            path(root + f"{action}/", mutation(kind, action, input_type))
        )

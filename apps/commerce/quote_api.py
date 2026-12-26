from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.middleware.csrf import get_token
from django.urls import path
from django.utils.cache import add_never_cache_headers
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers as s
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny

from apps.accounts.authentication import CustomerSessionAuthentication
from apps.catalog.views import envelope_schema, page, validated
from apps.inventory.serializers import IDEMPOTENCY, Input, idempotency_key
from common.api.responses import error_response, success_response
from common.api.schemas import ErrorEnvelope
from common.api.views import BusinessAPIView

from .pricing_api import (
    BoundedJSONParser,
    PreviewLine,
    PreviewLineData,
    SelectedPromotionData,
)
from .services import quote_access, quotes
from .services.eligibility import normalize_pin
from .services.promotions import MAX_SKUS

CSRF = OpenApiParameter(
    "X-CSRFToken",
    str,
    OpenApiParameter.HEADER,
    required=True,
    description="Use data.csrf_token from GET /api/v1/auth/csrf/ with its browser cookie.",
)


class PublicMarketData(s.Serializer):
    code = s.CharField()
    currency = s.CharField()


class PublicMarketListData(s.Serializer):
    markets = PublicMarketData(many=True)


class PublicPriceData(s.Serializer):
    sku_id = s.UUIDField(source="offer.listing.variant_id")
    sku = s.CharField(source="offer.listing.variant.sku")
    product = s.CharField(source="offer.listing.variant.product.name")
    label = s.CharField(source="offer.listing.variant.label")
    currency = s.CharField(source="offer.currency")
    price_version_id = s.UUIDField(source="approval.version_id")
    unit_price_minor = s.CharField(source="approval.version.amount_minor")


class QuoteRequest(Input):
    pin = s.CharField(max_length=12)
    lines = PreviewLine(many=True, max_length=MAX_SKUS, allow_empty=False)

    def validate_pin(self, value):
        try:
            return normalize_pin(value)
        except ValueError as error:
            raise s.ValidationError(str(error)) from None


class GuestSessionData(s.Serializer):
    csrf_token = s.CharField()


class EligibilityData(s.Serializer):
    eligible = s.BooleanField()
    reason = s.CharField(allow_null=True)


class QuoteData(s.Serializer):
    id = s.UUIDField()
    currency = s.CharField()
    issued_at = s.DateTimeField()
    expires_at = s.DateTimeField()
    calculation_policy = s.CharField()
    subtotal_minor = s.CharField()
    discount_minor = s.CharField()
    net_minor = s.CharField()
    promotion = SelectedPromotionData(allow_null=True)
    lines = PreviewLineData(many=True)
    additional_charges_resolved = s.BooleanField()
    stock_reserved = s.BooleanField()


def quote_data(quote):
    return QuoteData(
        {
            "id": quote.id,
            "currency": quote.currency,
            "issued_at": quote.issued_at,
            "expires_at": quote.expires_at,
            "calculation_policy": quote.calculation_policy,
            "subtotal_minor": quote.subtotal_minor,
            "discount_minor": quote.discount_minor,
            "net_minor": quote.net_minor,
            "promotion": quote.promotion,
            "lines": quote.lines.order_by("sku_id"),
            "additional_charges_resolved": False,
            "stock_reserved": False,
        }
    ).data


def documented(
    name, summary, output, *, payload=None, write=False, quote=False, paginated=False
):
    return extend_schema(
        operation_id=f"commerce_public_{name}",
        tags=["commerce"],
        summary=summary,
        description="Synthetic launch commerce. Monetary values are INR minor-unit strings. "
        "Merchandise quotes exclude unresolved charges and do not reserve stock.",
        request=payload,
        parameters=([CSRF] if write else []) + ([IDEMPOTENCY] if quote else []),
        responses={
            200: envelope_schema(output, paginated),
            **({201: envelope_schema(output, False)} if quote else {}),
            **{code: ErrorEnvelope for code in (400, 403, 404, 409, 429, 503)},
        },
    )


class PublicCommerceView(BusinessAPIView):
    authentication_classes = [CustomerSessionAuthentication]
    permission_classes = [AllowAny]
    parser_classes = [BoundedJSONParser]
    family = "eligibility"

    def perform_authentication(self, request):
        if request.method == "POST":
            if not quotes.enabled():
                raise Http404
            address = request.META.get("REMOTE_ADDR", "unknown")
            quote_access.throttle(
                "public", "ip", address, settings.COMMERCE_IP_PER_MINUTE, 60
            )
            quote_access.throttle(
                "public", "ip", address, settings.COMMERCE_IP_BURST, 10
            )
        super().perform_authentication(request)
        if request.method == "POST":
            owner = quote_access.buyer_scope(request)
            if not owner and self.family == "eligibility":
                quote_access.throttle("unbound", "ip", address, 30, 60)
            if owner:
                maximum = 10 if self.family == "quote" else 30
                quote_access.throttle(self.family, "owner", owner, maximum, 60)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response

    def handle_exception(self, exc):
        if isinstance(exc, quotes.QuoteConflict):
            return error_response(
                409,
                message="Merchandise quote unavailable.",
                errors={"reason": [exc.get_codes()]},
            )
        return super().handle_exception(exc)


class Markets(PublicCommerceView):
    @documented("markets", "List available merchandise markets", PublicMarketListData)
    @transaction.atomic
    def get(self, request):
        at = quotes.database_time(read_only=True)
        rows = quotes.markets_at(at).order_by("code") if quotes.enabled() else []
        return success_response({"markets": PublicMarketData(rows, many=True).data})


class Listings(PublicCommerceView):
    @documented(
        "listings",
        "List current market merchandise prices",
        PublicPriceData,
        paginated=True,
    )
    @transaction.atomic
    def get(self, request, market):
        at = quotes.database_time(read_only=True)
        return page(
            request,
            quotes.public_prices(quotes.gate_market(market, at), at),
            PublicPriceData,
        )


class ListingDetail(PublicCommerceView):
    @documented("listing", "Read a current market merchandise price", PublicPriceData)
    @transaction.atomic
    def get(self, request, market, sku_id):
        at = quotes.database_time(read_only=True)
        row = (
            quotes.public_prices(quotes.gate_market(market, at), at)
            .filter(offer__listing__variant_id=sku_id)
            .first()
        )
        if row is None:
            raise Http404
        return success_response(PublicPriceData(row).data)


class GuestSession(PublicCommerceView):
    @documented(
        "session", "Bootstrap a merchandise quote session", GuestSessionData, write=True
    )
    def post(self, request):
        if request.data:
            raise s.ValidationError("Unexpected request fields.")
        quote_access.bootstrap(request)
        return success_response({"csrf_token": get_token(request._request)})


class Eligibility(PublicCommerceView):
    @documented(
        "eligibility",
        "Check destination and merchandise eligibility",
        EligibilityData,
        payload=QuoteRequest,
        write=True,
    )
    def post(self, request, market):
        values = validated(QuoteRequest, request.data)
        quantities = quotes.canonical_quantities(values["lines"])
        try:
            quotes.assess(market, values["pin"], quantities)
        except quotes.QuoteConflict as error:
            return success_response({"eligible": False, "reason": error.get_codes()})
        return success_response({"eligible": True, "reason": None})


class IssueQuote(PublicCommerceView):
    family = "quote"

    @documented(
        "issue_quote",
        "Issue or replay a merchandise quote",
        QuoteData,
        payload=QuoteRequest,
        write=True,
        quote=True,
    )
    def post(self, request, market):
        owner = quote_access.buyer_scope(request)
        if owner is None:
            raise PermissionDenied
        values = validated(QuoteRequest, request.data)
        quote, created = quotes.issue(
            owner,
            idempotency_key(request),
            market,
            values["pin"],
            quotes.canonical_quantities(values["lines"]),
        )
        return success_response(quote_data(quote), status_code=201 if created else 200)


class RevalidateQuote(PublicCommerceView):
    @documented(
        "revalidate_quote", "Revalidate a merchandise quote", QuoteData, write=True
    )
    def post(self, request, market, quote_id):
        owner = quote_access.buyer_scope(request)
        if owner is None:
            raise Http404
        if request.data:
            raise s.ValidationError("Unexpected request fields.")
        return success_response(quote_data(quotes.revalidate(owner, market, quote_id)))


urlpatterns = [
    path("markets/", Markets.as_view()),
    path("markets/<slug:market>/listings/", Listings.as_view()),
    path("markets/<slug:market>/listings/<uuid:sku_id>/", ListingDetail.as_view()),
    path("commerce/session/", GuestSession.as_view()),
    path("markets/<slug:market>/eligibility/", Eligibility.as_view()),
    path("markets/<slug:market>/quotes/", IssueQuote.as_view()),
    path(
        "markets/<slug:market>/quotes/<uuid:quote_id>/revalidate/",
        RevalidateQuote.as_view(),
    ),
]

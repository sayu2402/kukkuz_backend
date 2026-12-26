from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from json import dumps, loads
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import F
from django.http import Http404
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import APIException, ValidationError

from apps.inventory.availability import quote_availability

from ..pricing_models import OfferKind
from ..quote_models import FulfilmentCoverage, QuoteLine, QuoteSnapshot
from .commands import CommerceConflict
from .eligibility import current_listings, current_markets
from .pricing import market_schedules, matching_candidates, resolve_prices
from .promotions import POLICY_VERSION, MerchandiseLine, calculate, normalize_quantities


class QuoteConflict(APIException):
    status_code = 409

    def __init__(self, reason: str):
        super().__init__(f"Merchandise quote unavailable. {reason}.", code=reason)


@dataclass(frozen=True)
class QuoteEvaluation:
    terms: dict
    approvals: dict[UUID, int]
    coverage_key: str
    expires_at: datetime


def enabled() -> bool:
    return settings.COMMERCE_QUOTES_ENABLED and settings.CATALOG_SYNTHETIC_PUBLICATION


def database_time(*, read_only: bool) -> datetime:
    with connection.cursor() as cursor:
        cursor.execute(
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            if read_only
            else "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
        )
        cursor.execute("SELECT statement_timestamp()")
        return cursor.fetchone()[0]


def markets_at(at):
    return current_markets(at).filter(
        policy__fulfilmentcoverage__id=1,
        policy__fulfilmentcoverage__synthetic=True,
        policy__fulfilmentcoverage__enabled=True,
        policy__fulfilmentcoverage__approved_until__gt=at,
        policy__fulfilmentcoverage__location__active=True,
    )


def gate_market(code, at):
    if not enabled():
        raise Http404
    market = markets_at(at).filter(code=code).first()
    if market is None:
        raise Http404
    return market


def public_prices(market, at):
    return (
        market_schedules(market)
        .filter(
            period__contains=at,
            offer__kind=OfferKind.PRICE,
            offer__listing__in=current_listings(at).filter(market=market),
            approval__listing_approval_id=F("offer__listing__approval_id"),
        )
        .select_related("offer__listing__variant__product")
        .order_by("offer__listing__variant_id")
    )


def canonical_quantities(lines: list[dict]) -> dict[UUID, int]:
    try:
        return normalize_quantities(lines)
    except ValueError as error:
        raise ValidationError({"lines": [str(error)]}) from None


def evaluate(
    market, pin: str, quantities: dict[UUID, int], at: datetime
) -> QuoteEvaluation:
    coverage = FulfilmentCoverage.objects.filter(
        pk=1,
        market_policy_id=market.policy_id,
        enabled=True,
        synthetic=True,
        approved_until__gt=at,
        location__active=True,
    ).first()
    if (
        coverage is None
        or not market.policy.rules.filter(pin=pin, allowed=True).exists()
    ):
        raise QuoteConflict("destination_unavailable")

    listings = {
        row.variant_id: row
        for row in current_listings(at)
        .filter(market=market, variant_id__in=quantities)
        .select_related("variant", "approval__food_version")
    }
    if len(listings) != len(quantities):
        raise QuoteConflict("merchandise_unavailable")
    schedules = market_schedules(market)
    try:
        prices = resolve_prices(schedules.filter(period__contains=at), listings)
    except CommerceConflict:
        raise QuoteConflict("merchandise_unavailable") from None
    stock_deadline = quote_availability(coverage.location_id, quantities, at)
    if stock_deadline is None:
        raise QuoteConflict("merchandise_unavailable")

    products = {sku: row.variant.product_id for sku, row in listings.items()}
    promo_schedules = list(
        schedules.filter(offer__kind=OfferKind.PROMOTION, period__endswith__gt=at)
    )
    applicable = {
        item.version_id
        for item in matching_candidates(promo_schedules, products)
        if item.matches
    }
    active = [
        row
        for row in promo_schedules
        if at in row.period and row.approval.version_id in applicable
    ]
    terms = calculate(
        [
            MerchandiseLine(
                sku,
                quantities[sku],
                row.approval.version_id,
                row.approval.version.amount_minor,
            )
            for sku, row in prices.items()
        ],
        matching_candidates(active, products),
    )
    if terms["promotion"]:
        terms["promotion"]["matches"] = {
            str(sku): rules for sku, rules in terms["promotion"]["matches"].items()
        }
    terms = loads(dumps(terms, default=str))
    deadlines = [
        at + timedelta(seconds=settings.COMMERCE_QUOTE_SECONDS),
        market.policy.valid_until,
        coverage.approved_until,
        stock_deadline,
        *(row.approval.valid_until for row in listings.values()),
        *(row.approval.food_version.valid_until for row in listings.values()),
        *(row.period.upper for row in prices.values()),
        *(
            row.period.lower if row.period.lower > at else row.period.upper
            for row in promo_schedules
            if row.approval.version_id in applicable
        ),
    ]
    return QuoteEvaluation(
        terms=terms,
        approvals={sku: row.approval_id for sku, row in listings.items()},
        coverage_key=sha256(
            f"{coverage.location_id}:{coverage.approved_until.isoformat()}".encode()
        ).hexdigest(),
        expires_at=min(deadlines),
    )


@transaction.atomic
def assess(code: str, pin: str, quantities: dict[UUID, int]) -> None:
    at = database_time(read_only=True)
    evaluate(gate_market(code, at), pin, quantities, at)


@sensitive_variables("owner", "key", "pin", "quantities")
def issue(
    owner: str, key: str, code: str, pin: str, quantities: dict[UUID, int]
) -> tuple[QuoteSnapshot, bool]:
    fingerprint = sha256(
        dumps(
            [code, pin, sorted((str(sku), count) for sku, count in quantities.items())]
        ).encode()
    ).hexdigest()
    key = salted_hmac(
        "commerce.quote.idempotency", f"{owner}:{key}", algorithm="sha256"
    ).hexdigest()
    for _ in range(3):
        try:
            return _issue(owner, key, code, pin, quantities, fingerprint)
        except DatabaseError as error:
            sqlstate = getattr(error.__cause__, "sqlstate", None)
            if sqlstate not in {"40001", "23505", "40P01"}:
                raise
    raise QuoteConflict("retry_request")


@sensitive_variables("owner", "key", "pin", "quantities")
@transaction.atomic
def _issue(
    owner, key, code, pin, quantities, fingerprint
) -> tuple[QuoteSnapshot, bool]:
    at = database_time(read_only=False)
    market = gate_market(code, at)
    previous = QuoteSnapshot.objects.filter(owner=owner, request_key=key).first()
    if previous:
        if previous.request_hash != fingerprint or previous.retain_until <= at:
            raise QuoteConflict("idempotency_conflict")
        return previous, False
    result = evaluate(market, pin, quantities, at)
    terms = result.terms
    promotion = terms["promotion"]
    quote = QuoteSnapshot.objects.create(
        owner=owner,
        request_key=key,
        request_hash=fingerprint,
        market=market,
        market_policy_id=market.policy_id,
        currency=market.currency,
        pin=pin,
        issued_at=at,
        expires_at=result.expires_at,
        retain_until=at + timedelta(seconds=settings.COMMERCE_RETENTION_SECONDS),
        calculation_policy=POLICY_VERSION,
        promotion=promotion,
        promotion_version_id=promotion["version_id"] if promotion else None,
        coverage_key=result.coverage_key,
        **{
            key: int(terms[key])
            for key in ("subtotal_minor", "discount_minor", "net_minor")
        },
    )
    QuoteLine.objects.bulk_create(
        [
            QuoteLine(
                quote=quote,
                sku_id=line["sku_id"],
                price_version_id=line["price_version_id"],
                listing_approval_id=result.approvals[UUID(line["sku_id"])],
                quantity=line["quantity"],
                **{
                    key: int(line[key])
                    for key in (
                        "unit_price_minor",
                        "subtotal_minor",
                        "discount_minor",
                        "net_minor",
                    )
                },
            )
            for line in terms["lines"]
        ]
    )
    return quote, True


def revalidate_current(
    owner: str, market_code: str, quote_id: UUID, at: datetime
) -> QuoteSnapshot:
    """Recheck terms inside the caller's transaction and inventory locks.

    A future checkout owns lock acquisition, order placement and stock posting.
    """
    if not enabled():
        raise Http404
    quote = QuoteSnapshot.objects.filter(
        owner=owner, market__code=market_code, pk=quote_id
    ).first()
    if quote is None:
        raise Http404
    if quote.expires_at <= at:
        raise QuoteConflict("quote_expired")
    old_lines = list(quote.lines.order_by("sku_id"))
    try:
        market = gate_market(market_code, at)
        result = evaluate(
            market, quote.pin, {line.sku_id: line.quantity for line in old_lines}, at
        )
    except Http404, QuoteConflict:
        raise QuoteConflict("quote_stale") from None
    terms = result.terms
    if (
        quote.market_policy_id != market.policy_id
        or quote.currency != market.currency
        or quote.calculation_policy != POLICY_VERSION
        or quote.coverage_key != result.coverage_key
        or quote.promotion != terms["promotion"]
        or any(
            str(getattr(quote, key)) != terms[key]
            for key in ("subtotal_minor", "discount_minor", "net_minor")
        )
        or any(
            old.listing_approval_id != result.approvals[old.sku_id]
            or str(old.price_version_id) != new["price_version_id"]
            or any(
                str(getattr(old, field)) != new[field]
                for field in (
                    "unit_price_minor",
                    "subtotal_minor",
                    "discount_minor",
                    "net_minor",
                )
            )
            for old, new in zip(old_lines, terms["lines"], strict=True)
        )
    ):
        raise QuoteConflict("quote_stale")
    return quote


@transaction.atomic
def revalidate(owner: str, code: str, quote_id: UUID) -> QuoteSnapshot:
    return revalidate_current(owner, code, quote_id, database_time(read_only=True))

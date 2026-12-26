from datetime import datetime
from json import dumps, loads
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.views.decorators.debug import sensitive_variables
from psycopg.types.json import Jsonb
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.catalog.models import ProductCategory
from apps.staff.models import StaffIdentity, StaffSession

from ..pricing_models import OfferKind, OfferSchedule, PromotionScope
from .commands import CommerceConflict
from .eligibility import current_listings, current_markets
from .promotions import (
    POLICY_VERSION,
    Candidate,
    MerchandiseLine,
    calculate,
    normalize_quantities,
)


@sensitive_variables("session", "values")
@transaction.atomic
def offer_command(
    session: StaffSession,
    kind: str,
    action: str,
    target: UUID | None,
    key: str,
    values: dict,
) -> dict:
    if not settings.CATALOG_SYNTHETIC_PUBLICATION:
        raise PermissionDenied
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.commerce_offer_command(%s,%s,%s,%s,%s,%s)",
                [
                    session.digest,
                    kind,
                    action,
                    target,
                    key,
                    Jsonb(loads(dumps(values, default=str))),
                ],
            )
            result = cursor.fetchone()[0]
    except DatabaseError as error:
        code = getattr(error.__cause__, "sqlstate", None)
        if code == "42501":
            raise PermissionDenied from None
        if code == "P0002":
            raise Http404 from None
        if code in {
            "P0509",
            "23P01",
            "23505",
            "23503",
            "23514",
            "22001",
            "22003",
            "22P02",
        }:
            raise CommerceConflict from None
        raise
    return loads(result) if isinstance(result, str) else result


def matching_candidates(schedules, products: dict[UUID, UUID]) -> list[Candidate]:
    memberships: dict[UUID, set[UUID]] = {}
    for product_id, category_id in ProductCategory.objects.filter(
        product_id__in=set(products.values()), category__archived_at__isnull=True
    ).values_list("product_id", "category_id"):
        memberships.setdefault(product_id, set()).add(category_id)

    by_version: dict[UUID, list[tuple[str, UUID]]] = {}
    scopes = PromotionScope.objects.filter(
        version_id__in=[schedule.approval.version_id for schedule in schedules]
    ).values_list("version_id", "product_id", "category_id", "sku_id")
    for version_id, product_id, category_id, sku_id in scopes:
        scope = (
            ("product", product_id)
            if product_id
            else (("category", category_id) if category_id else ("sku", sku_id))
        )
        by_version.setdefault(version_id, []).append(scope)

    candidates = []
    for schedule in schedules:
        version = schedule.approval.version
        matches = {}
        for sku, product in products.items():
            rules = [
                {"kind": kind, "id": str(identifier), "product_id": str(product)}
                for kind, identifier in sorted(by_version.get(version.id, []))
                if (kind == "sku" and identifier == sku)
                or (kind == "product" and identifier == product)
                or (
                    kind == "category" and identifier in memberships.get(product, set())
                )
            ]
            if version.whole_market:
                rules.append(
                    {
                        "kind": "market",
                        "id": str(schedule.offer.market_id),
                        "product_id": str(product),
                    }
                )
            if rules:
                matches[sku] = rules
        candidates.append(
            Candidate(
                schedule.offer_id,
                version.id,
                version.priority,
                version.amount_minor,
                version.basis_points,
                version.cap_minor,
                version.minimum_minor,
                matches,
            )
        )
    return candidates


def market_schedules(market):
    return OfferSchedule.objects.filter(
        offer__market=market,
        offer__currency=market.currency,
        offer__archived=False,
        cancelled=False,
        approval__market_policy_id=market.policy_id,
    ).select_related("offer__listing", "approval__version")


def resolve_prices(schedules, listings):
    resolved = {}
    for schedule in schedules.filter(
        offer__kind=OfferKind.PRICE,
        offer__listing_id__in=[row.id for row in listings.values()],
    ):
        sku = schedule.offer.listing.variant_id
        if (
            sku in resolved
            or schedule.approval.listing_approval_id != listings[sku].approval_id
        ):
            raise CommerceConflict
        resolved[sku] = schedule
    if len(resolved) != len(listings):
        raise CommerceConflict
    return resolved


@transaction.atomic
def preview(
    session: StaffSession,
    market_id: UUID,
    lines: list[dict],
    evaluate_at: datetime | None = None,
) -> dict:
    if not settings.CATALOG_SYNTHETIC_PUBLICATION:
        raise PermissionDenied
    with connection.cursor() as cursor:
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        cursor.execute("SELECT statement_timestamp()")
        now = cursor.fetchone()[0]
    if not StaffSession.objects.filter(
        pk=session.pk,
        identity_id=session.identity_id,
        expires_at__gt=now,
        identity__enabled=True,
        identity__totp_nonce__isnull=False,
        identity__role=StaffIdentity.Role.OWNER,
    ).exists():
        raise PermissionDenied
    if evaluate_at is not None and evaluate_at < now:
        raise ValidationError(
            {
                "evaluate_at": [
                    "Use a future timestamp or omit it for current evaluation."
                ]
            }
        )
    at = evaluate_at or now
    try:
        quantities = normalize_quantities(lines)
    except ValueError as error:
        raise ValidationError({"lines": [str(error)]}) from None
    market = current_markets().filter(pk=market_id, policy__valid_until__gt=at).first()
    if market is None:
        raise CommerceConflict
    listings = {
        item.variant_id: item
        for item in current_listings()
        .filter(market=market, variant_id__in=quantities, approval__valid_until__gt=at)
        .select_related("variant", "approval__food_version")
        if item.approval.food_version.valid_until > at
    }
    if len(listings) != len(quantities):
        raise CommerceConflict
    schedules = market_schedules(market).filter(period__contains=at)
    resolved = resolve_prices(schedules, listings)
    result = calculate(
        [
            MerchandiseLine(
                sku,
                quantities[sku],
                schedule.approval.version_id,
                schedule.approval.version.amount_minor,
            )
            for sku, schedule in resolved.items()
        ],
        matching_candidates(
            list(schedules.filter(offer__kind=OfferKind.PROMOTION)),
            {sku: item.variant.product_id for sku, item in listings.items()},
        ),
    )
    return {
        "calculation_policy": POLICY_VERSION,
        "evaluated_at": at,
        "currency": market.currency,
        **result,
    }

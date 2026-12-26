import re
from uuid import UUID

from django.conf import settings
from django.db.models import F
from django.db.models.functions import Now

from apps.catalog.selectors import active_variants, public_products

from ..models import Listing, Market, State


def normalize_pin(value: str) -> str:
    pin = value.strip()
    if not re.fullmatch(r"[1-9][0-9]{5}", pin):
        raise ValueError("Enter a six-digit Indian PIN code.")
    return pin


def current_markets(at=None):
    if not settings.CATALOG_SYNTHETIC_PUBLICATION:
        return Market.objects.none()
    return Market.objects.filter(
        country="IN",
        currency="INR",
        state=State.ACTIVE,
        policy__market_id=F("pk"),
        policy__synthetic=True,
        policy__valid_until__gt=at if at is not None else Now(),
    )


def current_listings(at=None):
    return Listing.objects.filter(
        market__in=current_markets(at),
        state=State.ACTIVE,
        approval__listing_id=F("pk"),
        approval__policy_id=F("market__policy_id"),
        approval__synthetic=True,
        approval__valid_until__gt=at if at is not None else Now(),
        approval__label__variant_id=F("variant_id"),
        approval__label__version_id=F("approval__food_version_id"),
        approval__food_version_id=F("variant__product__food_profile_version_id"),
        variant__in=active_variants().filter(product__in=public_products(at)),
    )


def eligible(market_id: UUID, variant_id: UUID, destination: str) -> bool:
    try:
        pin = normalize_pin(destination)
    except ValueError:
        return False
    return (
        current_listings()
        .filter(
            market_id=market_id,
            variant_id=variant_id,
            market__policy__rules__pin=pin,
            market__policy__rules__allowed=True,
        )
        .exists()
    )

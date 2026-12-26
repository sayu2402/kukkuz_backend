from uuid import uuid4

from django.db import models
from django.db.models import F, Q


class FulfilmentCoverage(models.Model):
    # The launch configuration has exactly one possible slot.
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    market_policy = models.ForeignKey("commerce.MarketPolicy", on_delete=models.PROTECT)
    location = models.ForeignKey("inventory.Location", on_delete=models.PROTECT)
    approved_until = models.DateTimeField()
    synthetic = models.BooleanField(default=True)
    enabled = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(id=1), name="commerce_single_launch_warehouse"
            ),
        ]


class QuoteSnapshot(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    owner = models.CharField(max_length=64)
    request_key = models.CharField(max_length=100)
    request_hash = models.CharField(max_length=64)
    market = models.ForeignKey("commerce.Market", on_delete=models.PROTECT)
    market_policy = models.ForeignKey("commerce.MarketPolicy", on_delete=models.PROTECT)
    currency = models.CharField(max_length=3)
    pin = models.CharField(max_length=6)
    issued_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    retain_until = models.DateTimeField(db_index=True)
    coverage_key = models.CharField(max_length=64)
    calculation_policy = models.CharField(max_length=32)
    promotion = models.JSONField(null=True)
    promotion_version = models.ForeignKey(
        "commerce.OfferVersion", null=True, on_delete=models.PROTECT
    )
    subtotal_minor = models.PositiveBigIntegerField()
    discount_minor = models.PositiveBigIntegerField()
    net_minor = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("owner", "request_key"), name="commerce_quote_owner_retry"
            ),
            models.CheckConstraint(
                condition=Q(
                    issued_at__lt=F("expires_at"), expires_at__lte=F("retain_until")
                ),
                name="commerce_quote_valid_window",
            ),
            models.CheckConstraint(
                condition=Q(
                    subtotal_minor=F("discount_minor") + F("net_minor"),
                    subtotal_minor__lte=10**13,
                    currency="INR",
                    pin__regex=r"^[1-9][0-9]{5}$",
                ),
                name="commerce_quote_totals",
            ),
        ]


class QuoteLine(models.Model):
    quote = models.ForeignKey(
        QuoteSnapshot, related_name="lines", on_delete=models.CASCADE
    )
    sku = models.ForeignKey("catalog.ProductVariant", on_delete=models.PROTECT)
    listing_approval = models.ForeignKey(
        "commerce.ListingApproval", on_delete=models.PROTECT
    )
    price_version = models.ForeignKey("commerce.OfferVersion", on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    unit_price_minor = models.PositiveBigIntegerField()
    subtotal_minor = models.PositiveBigIntegerField()
    discount_minor = models.PositiveBigIntegerField()
    net_minor = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("quote", "sku"), name="commerce_quote_unique_sku"
            ),
            models.CheckConstraint(
                condition=Q(
                    quantity__range=(1, 1000),
                    unit_price_minor__range=(1, 10**9),
                    subtotal_minor=F("unit_price_minor") * F("quantity"),
                )
                & Q(subtotal_minor=F("discount_minor") + F("net_minor")),
                name="commerce_quote_line_totals",
            ),
        ]

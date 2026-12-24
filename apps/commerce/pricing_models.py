from uuid import uuid4

from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeOperators
from django.db import models
from django.db.models import Q


class OfferKind(models.TextChoices):
    PRICE = "price"
    PROMOTION = "promotion"


class Offer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    kind = models.CharField(max_length=9, choices=OfferKind.choices)
    market = models.ForeignKey("commerce.Market", on_delete=models.PROTECT)
    listing = models.OneToOneField(
        "commerce.Listing", null=True, on_delete=models.PROTECT
    )
    currency = models.CharField(max_length=3)
    revision = models.PositiveBigIntegerField(default=1)
    archived = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(currency="INR", revision__gte=1)
                & (
                    Q(kind="price", listing__isnull=False)
                    | Q(kind="promotion", listing__isnull=True)
                ),
                name="commerce_offer_identity",
            ),
        ]
        indexes = [models.Index(fields=["kind", "market", "id"])]


class OfferVersion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    offer = models.ForeignKey(Offer, on_delete=models.PROTECT)
    number = models.PositiveBigIntegerField()
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    amount_minor = models.PositiveBigIntegerField(null=True)
    basis_points = models.PositiveSmallIntegerField(null=True)
    cap_minor = models.PositiveBigIntegerField(null=True)
    minimum_minor = models.PositiveBigIntegerField(null=True)
    priority = models.IntegerField(default=0)
    whole_market = models.BooleanField(default=False)
    author = models.ForeignKey(
        "staff.StaffIdentity", on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["offer", "number"], name="commerce_offer_version_number"
            ),
            models.CheckConstraint(
                condition=Q(ends_at__gt=models.F("starts_at")),
                name="commerce_offer_version_interval",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        amount_minor__isnull=False,
                        amount_minor__gte=1,
                        amount_minor__lte=10**13,
                        basis_points__isnull=True,
                    )
                    | Q(
                        amount_minor__isnull=True,
                        basis_points__isnull=False,
                        basis_points__gte=1,
                        basis_points__lte=10000,
                    )
                ),
                name="commerce_offer_version_discount_type",
            ),
            models.CheckConstraint(
                condition=(
                    Q(cap_minor__isnull=True)
                    | Q(cap_minor__gte=1, cap_minor__lte=10**13)
                )
                & (
                    Q(minimum_minor__isnull=True)
                    | Q(minimum_minor__gte=1, minimum_minor__lte=10**13)
                ),
                name="commerce_offer_version_bounds",
            ),
        ]


class PromotionScope(models.Model):
    version = models.ForeignKey(OfferVersion, on_delete=models.PROTECT)
    product = models.ForeignKey("catalog.Product", null=True, on_delete=models.PROTECT)
    category = models.ForeignKey(
        "catalog.Category", null=True, on_delete=models.PROTECT
    )
    sku = models.ForeignKey(
        "catalog.ProductVariant", null=True, on_delete=models.PROTECT
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(product__isnull=False, category__isnull=True, sku__isnull=True)
                    | Q(product__isnull=True, category__isnull=False, sku__isnull=True)
                    | Q(product__isnull=True, category__isnull=True, sku__isnull=False)
                ),
                name="commerce_scope_exactly_one",
            ),
            models.UniqueConstraint(
                fields=["version", "product", "category", "sku"],
                nulls_distinct=False,
                name="commerce_scope_unique",
            ),
        ]


class OfferApproval(models.Model):
    version = models.OneToOneField(OfferVersion, on_delete=models.PROTECT)
    listing_approval = models.ForeignKey(
        "commerce.ListingApproval", null=True, on_delete=models.PROTECT
    )
    market_policy = models.ForeignKey("commerce.MarketPolicy", on_delete=models.PROTECT)
    actor = models.ForeignKey(
        "staff.StaffIdentity", on_delete=models.PROTECT, related_name="+"
    )
    evidence_reference = models.CharField(max_length=200)
    created_at = models.DateTimeField()


class OfferSchedule(models.Model):
    offer = models.ForeignKey(Offer, on_delete=models.PROTECT)
    approval = models.OneToOneField(OfferApproval, on_delete=models.PROTECT)
    period = DateTimeRangeField()
    cancelled = models.BooleanField(default=False)

    class Meta:
        constraints = [
            ExclusionConstraint(
                name="commerce_offer_schedule_no_overlap",
                expressions=[
                    ("offer", RangeOperators.EQUAL),
                    ("period", RangeOperators.OVERLAPS),
                ],
                condition=Q(cancelled=False),
            ),
        ]

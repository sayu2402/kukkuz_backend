from uuid import uuid4

from django.db import models
from django.db.models import Q


class State(models.TextChoices):
    DRAFT = "draft"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    ARCHIVED = "archived"


class Record(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    revision = models.PositiveBigIntegerField(default=1)
    state = models.CharField(max_length=10, choices=State.choices, default=State.DRAFT)

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=Q(state__in=State.values, revision__gte=1),
                name="%(app_label)s_%(class)s_valid_state_revision",
            )
        ]


class Market(Record):
    code = models.SlugField(max_length=24, unique=True)
    country = models.CharField(max_length=2)
    currency = models.CharField(max_length=3)
    policy = models.ForeignKey(
        "MarketPolicy", on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta(Record.Meta):
        constraints = Record.Meta.constraints + [
            models.CheckConstraint(
                condition=Q(
                    state="active", policy__isnull=False, country="IN", currency="INR"
                )
                | ~Q(state="active"),
                name="commerce_market_active_binding",
            ),
        ]


class MarketPolicy(models.Model):
    market = models.ForeignKey(
        Market, on_delete=models.PROTECT, related_name="policies"
    )
    version = models.PositiveBigIntegerField()
    evidence_reference = models.CharField(max_length=200)
    valid_until = models.DateTimeField()
    synthetic = models.BooleanField()
    approved_by = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("market", "version"), name="commerce_policy_version"
            ),
            models.CheckConstraint(
                condition=~Q(evidence_reference=""), name="commerce_policy_evidence"
            ),
        ]


class DestinationRule(models.Model):
    policy = models.ForeignKey(
        MarketPolicy, on_delete=models.PROTECT, related_name="rules"
    )
    pin = models.CharField(max_length=6)
    allowed = models.BooleanField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("policy", "pin"), name="commerce_one_pin_rule"
            ),
            models.CheckConstraint(
                condition=Q(pin__regex=r"^[1-9][0-9]{5}$"),
                name="commerce_normalized_pin",
            ),
        ]


class Listing(Record):
    market = models.ForeignKey(Market, on_delete=models.PROTECT)
    variant = models.ForeignKey("catalog.ProductVariant", on_delete=models.PROTECT)
    approval = models.ForeignKey(
        "ListingApproval", on_delete=models.PROTECT, null=True, related_name="+"
    )

    class Meta(Record.Meta):
        constraints = Record.Meta.constraints + [
            models.UniqueConstraint(
                fields=("market", "variant"), name="commerce_market_sku"
            ),
            models.CheckConstraint(
                condition=~Q(state="active") | Q(approval__isnull=False),
                name="commerce_listing_active_binding",
            ),
        ]


class ListingApproval(models.Model):
    listing = models.ForeignKey(
        Listing, on_delete=models.PROTECT, related_name="approvals"
    )
    version = models.PositiveBigIntegerField()
    policy = models.ForeignKey(MarketPolicy, on_delete=models.PROTECT)
    label = models.ForeignKey("food_profiles.VariantLabel", on_delete=models.PROTECT)
    food_version = models.ForeignKey(
        "food_profiles.FoodProfileVersion", on_delete=models.PROTECT
    )
    evidence_reference = models.CharField(max_length=200)
    valid_until = models.DateTimeField()
    synthetic = models.BooleanField()
    approved_by = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("listing", "version"), name="commerce_listing_version"
            ),
            models.CheckConstraint(
                condition=~Q(evidence_reference=""), name="commerce_listing_evidence"
            ),
        ]


class Event(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    actor = models.ForeignKey(
        "staff.StaffIdentity", on_delete=models.PROTECT, related_name="+"
    )
    action = models.CharField(max_length=32)
    target = models.UUIDField(null=True)
    subject = models.UUIDField()
    reason = models.CharField(max_length=250)
    key = models.CharField(max_length=128)
    fingerprint = models.CharField(max_length=64)
    result = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("actor", "action", "target", "key"),
                nulls_distinct=False,
                name="commerce_command_key",
            ),
        ]
        indexes = [models.Index(fields=("subject", "created_at"))]


# Register commerce pricing models with Django's app registry.
from . import pricing_models  # noqa: E402, F401
from . import quote_models  # noqa: E402, F401

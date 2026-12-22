from uuid import uuid4

from django.db import models
from django.db.models import F, Q


class Record(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True


class Location(Record):
    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=120)
    timezone = models.CharField(max_length=64)
    storage_policy_reference = models.CharField(max_length=180, blank=True)
    active = models.BooleanField(default=True)
    revision = models.PositiveBigIntegerField(default=1)


class LocationGrant(models.Model):
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    staff = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["location", "staff"], name="inventory_unique_grant"
            ),
        ]


class Scope(models.Model):
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    variant = models.ForeignKey("catalog.ProductVariant", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["location", "variant"], name="inventory_unique_scope"
            ),
        ]


class Batch(Record):
    variant = models.ForeignKey("catalog.ProductVariant", on_delete=models.PROTECT)
    label = models.ForeignKey(
        "food_profiles.VariantLabel", null=True, on_delete=models.PROTECT
    )
    source_key = models.CharField(max_length=100)
    original_lot_code = models.CharField(max_length=100)
    lot_key = models.CharField(max_length=100)
    manufactured_on = models.DateField(null=True)
    packed_on = models.DateField(null=True)
    marked_date = models.CharField(max_length=10, blank=True)
    date_kind = models.CharField(max_length=12, blank=True)
    expiry_at = models.DateTimeField(null=True)
    date_policy_reference = models.CharField(max_length=180, blank=True)
    provenance_reference = models.CharField(max_length=300, blank=True)
    synthetic = models.BooleanField(default=False)
    quarantined = models.BooleanField(default=True)
    revision = models.PositiveBigIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["variant", "source_key", "lot_key"], name="inventory_unique_lot"
            ),
            models.CheckConstraint(
                condition=Q(manufactured_on=None)
                | Q(packed_on=None)
                | Q(packed_on__gte=F("manufactured_on")),
                name="inventory_pack_date_order",
            ),
        ]
        indexes = [
            models.Index(
                fields=["variant", "quarantined", "expiry_at", "created_at", "id"],
                name="inventory_lot_eligibility_idx",
            ),
        ]


class Reviewer(models.Model):
    """Provisioned by the database custodian from verified qualifications."""

    staff = models.OneToOneField("staff.StaffIdentity", on_delete=models.PROTECT)
    qualification_reference = models.CharField(max_length=300)
    policy_reference = models.CharField(max_length=180)
    valid_until = models.DateTimeField()
    synthetic = models.BooleanField(default=False)


class Receipt(Record):
    batch = models.ForeignKey(Batch, on_delete=models.PROTECT)
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    source_document = models.CharField(max_length=150)
    source_line = models.CharField(max_length=60)
    quantity = models.PositiveBigIntegerField()
    received_by = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["location", "source_document", "source_line"],
                name="inventory_unique_source_line",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0), name="inventory_receipt_positive"
            ),
        ]


class Balance(models.Model):
    receipt = models.ForeignKey(Receipt, on_delete=models.PROTECT)
    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    physical = models.BigIntegerField(default=0)
    held = models.BigIntegerField(default=0)
    reserved = models.BigIntegerField(default=0)
    revision = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["receipt", "location"], name="inventory_unique_balance"
            ),
            models.CheckConstraint(
                condition=Q(
                    physical__gte=0, held__gte=0, held__lte=F("physical"), reserved=0
                ),
                name="inventory_quantity_rules",
            ),
        ]


class Operation(Record):
    actor = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)
    kind = models.CharField(max_length=20)
    batch = models.ForeignKey(Batch, null=True, on_delete=models.PROTECT)
    location = models.ForeignKey(Location, null=True, on_delete=models.PROTECT)
    destination = models.ForeignKey(
        Location, null=True, related_name="+", on_delete=models.PROTECT
    )
    receipt = models.ForeignKey(Receipt, null=True, on_delete=models.PROTECT)
    correction_of = models.ForeignKey("self", null=True, on_delete=models.PROTECT)
    quantity = models.PositiveBigIntegerField(default=0)
    from_hold = models.BooleanField(default=False)
    reason = models.CharField(max_length=250)
    evidence_reference = models.CharField(max_length=300, blank=True)
    policy_reference = models.CharField(max_length=180, blank=True)
    key = models.CharField(max_length=100)
    request_hash = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["actor", "key"], name="inventory_actor_request_key"
            ),
        ]
        indexes = [
            models.Index(
                fields=["batch", "-created_at", "-id"],
                name="inventory_batch_events_idx",
            ),
        ]


class Posted(models.Model):
    operation = models.OneToOneField(
        Operation, primary_key=True, on_delete=models.PROTECT
    )


class Movement(Record):
    operation = models.ForeignKey(Operation, on_delete=models.PROTECT)
    balance = models.ForeignKey(Balance, on_delete=models.PROTECT)
    sequence = models.PositiveBigIntegerField()
    physical_delta = models.BigIntegerField()
    held_delta = models.BigIntegerField()
    physical_after = models.BigIntegerField()
    held_after = models.BigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["balance", "sequence"], name="inventory_movement_sequence"
            ),
            models.UniqueConstraint(
                fields=["operation", "balance"], name="inventory_one_leg_per_balance"
            ),
            models.CheckConstraint(
                condition=~Q(physical_delta=0, held_delta=0),
                name="inventory_nonempty_leg",
            ),
            models.CheckConstraint(
                condition=Q(
                    physical_after__gte=0,
                    held_after__gte=0,
                    held_after__lte=F("physical_after"),
                ),
                name="inventory_movement_quantities",
            ),
        ]

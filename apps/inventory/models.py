from uuid import uuid4

from django.db import models
from django.db.models import F, Q
from django.db.models.lookups import Exact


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
                    physical__gte=0,
                    held__gte=0,
                    reserved__gte=0,
                    held__lte=F("physical") - F("reserved"),
                ),
                name="inventory_quantity_rules",
            ),
        ]


class Operation(Record):
    actor = models.ForeignKey(
        "staff.StaffIdentity", null=True, on_delete=models.PROTECT
    )
    reservation = models.ForeignKey("Reservation", null=True, on_delete=models.PROTECT)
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
            models.UniqueConstraint(
                fields=["reservation", "kind"],
                condition=Q(actor__isnull=True),
                name="inventory_system_reservation_event",
            ),
            models.CheckConstraint(
                condition=Q(
                    reservation__isnull=False,
                    kind__in=[
                        "reserve",
                        "extend",
                        "cancel",
                        "consume",
                        "expire",
                        "invalidate",
                    ],
                )
                | (
                    Q(reservation__isnull=True)
                    & ~Q(
                        kind__in=[
                            "reserve",
                            "extend",
                            "cancel",
                            "consume",
                            "expire",
                            "invalidate",
                        ]
                    )
                ),
                name="inventory_reservation_event_link",
            ),
            models.CheckConstraint(
                condition=Q(actor__isnull=False)
                | Q(reservation__isnull=False, kind__in=["expire", "invalidate"]),
                name="inventory_system_event_kind",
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
    reserved_delta = models.BigIntegerField(default=0, db_default=0)
    reserved_after = models.BigIntegerField(default=0, db_default=0)
    allocation = models.ForeignKey("Allocation", null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["balance", "sequence"], name="inventory_movement_sequence"
            ),
            models.UniqueConstraint(
                fields=["operation", "balance"], name="inventory_one_leg_per_balance"
            ),
            models.CheckConstraint(
                condition=~Q(physical_delta=0, held_delta=0, reserved_delta=0),
                name="inventory_nonempty_leg",
            ),
            models.CheckConstraint(
                condition=Q(
                    physical_after__gte=0,
                    held_after__gte=0,
                    reserved_after__gte=0,
                    held_after__lte=F("physical_after") - F("reserved_after"),
                ),
                name="inventory_movement_quantities",
            ),
        ]


class ReservationPolicy(models.Model):
    """Custodian-maintained synthetic development policy for one location."""

    location = models.OneToOneField(
        Location, primary_key=True, on_delete=models.PROTECT
    )
    storage_policy_reference = models.CharField(max_length=180)
    valid_until = models.DateTimeField()
    minimum_remaining_seconds = models.PositiveIntegerField()
    ttl_seconds = models.PositiveIntegerField(default=900)
    hard_lifetime_seconds = models.PositiveIntegerField(default=1800)
    max_extensions = models.PositiveSmallIntegerField(default=1)
    max_lines = models.PositiveSmallIntegerField(default=20)
    max_units = models.PositiveIntegerField(default=1000)
    max_allocations = models.PositiveSmallIntegerField(default=100)
    max_active = models.PositiveSmallIntegerField(default=100)
    allow_reserve = models.BooleanField(default=False)
    allow_consume = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    ttl_seconds__range=(1, 86400),
                    hard_lifetime_seconds__lte=86400,
                    hard_lifetime_seconds__gte=F("ttl_seconds"),
                    max_extensions__lte=1,
                    max_lines__range=(1, 100),
                    max_units__range=(1, 1000000),
                    max_allocations__range=(1, 500),
                    max_active__range=(1, 500),
                    minimum_remaining_seconds__gte=1,
                )
                & ~Q(storage_policy_reference=""),
                name="inventory_reservation_policy_limits",
            ),
        ]


class Reservation(Record):
    class State(models.TextChoices):
        ACTIVE = "active"
        CANCELLED = "cancelled"
        EXPIRED = "expired"
        INVALIDATED = "invalidated"
        CONSUMED = "consumed"

    location = models.ForeignKey(Location, on_delete=models.PROTECT)
    created_by = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)
    customer = models.ForeignKey("accounts.User", null=True, on_delete=models.PROTECT)
    guest_binding = models.UUIDField(null=True, editable=False)
    state = models.CharField(max_length=12, choices=State.choices, default=State.ACTIVE)
    revision = models.PositiveBigIntegerField(default=1)
    expires_at = models.DateTimeField()
    hard_expires_at = models.DateTimeField()
    extension_count = models.PositiveSmallIntegerField(default=0)
    terminal_at = models.DateTimeField(null=True)
    watermark = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(customer__isnull=True) | Q(guest_binding__isnull=True),
                name="inventory_reservation_single_owner",
            ),
            models.CheckConstraint(
                condition=Q(
                    expires_at__gt=F("created_at"),
                    expires_at__lte=F("hard_expires_at"),
                    extension_count__lte=1,
                    revision__gte=1,
                ),
                name="inventory_reservation_deadline",
            ),
            models.CheckConstraint(
                condition=Q(state="active", terminal_at__isnull=True)
                | Q(
                    state__in=["cancelled", "expired", "invalidated", "consumed"],
                    terminal_at__isnull=False,
                ),
                name="inventory_reservation_state",
            ),
        ]
        indexes = [
            models.Index(
                fields=["expires_at", "id"],
                condition=Q(state="active"),
                name="inventory_res_active_due",
            ),
            models.Index(
                fields=["location", "state", "id"], name="inventory_res_loc_state"
            ),
        ]


class ReservationLine(Record):
    reservation = models.ForeignKey(
        Reservation, on_delete=models.PROTECT, related_name="lines"
    )
    variant = models.ForeignKey("catalog.ProductVariant", on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["reservation", "variant"], name="inventory_reservation_sku"
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0), name="inventory_reservation_line_positive"
            ),
        ]


class Allocation(Record):
    line = models.ForeignKey(
        ReservationLine, on_delete=models.PROTECT, related_name="allocations"
    )
    balance = models.ForeignKey(Balance, on_delete=models.PROTECT)
    version = models.ForeignKey(
        "food_profiles.FoodProfileVersion", on_delete=models.PROTECT
    )
    quantity = models.PositiveIntegerField()
    rank = models.PositiveIntegerField()
    expiry_cutoff = models.DateTimeField()
    minimum_remaining_seconds = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["line", "balance"], name="inventory_reservation_balance"
            ),
            models.UniqueConstraint(
                fields=["line", "rank"], name="inventory_reservation_rank"
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=0, rank__gt=0),
                name="inventory_allocation_positive",
            ),
        ]


class EligibilityStop(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    product = models.ForeignKey("catalog.Product", null=True, on_delete=models.PROTECT)
    version = models.ForeignKey(
        "food_profiles.FoodProfileVersion", null=True, on_delete=models.PROTECT
    )
    batch = models.ForeignKey(Batch, null=True, on_delete=models.PROTECT)
    balance = models.ForeignKey(Balance, null=True, on_delete=models.PROTECT)
    location = models.ForeignKey(Location, null=True, on_delete=models.PROTECT)
    reason = models.CharField(max_length=40)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Exact(
                    models.Func(
                        "product",
                        "version",
                        "batch",
                        "balance",
                        "location",
                        function="NUM_NONNULLS",
                        output_field=models.IntegerField(),
                    ),
                    1,
                ),
                name="inventory_eligibility_stop_scope",
            ),
        ]


RESERVATION_STATES = Reservation.State.choices

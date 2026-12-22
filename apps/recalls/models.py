from django.db import models
from django.db.models import Q

from apps.inventory.models import Record


class Incident(Record):
    reference = models.CharField(max_length=64, unique=True)
    state = models.CharField(max_length=20, default="investigation")
    revision = models.PositiveBigIntegerField(default=1)
    reporter = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)
    review_revision = models.PositiveBigIntegerField(null=True)
    reviewer = models.ForeignKey(
        "staff.StaffIdentity", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(
                    state__in=[
                        "investigation",
                        "active",
                        "assessment",
                        "disposition",
                        "review",
                        "closed",
                    ]
                ),
                name="recall_incident_state",
            ),
        ]


class Rule(Record):
    incident = models.ForeignKey(Incident, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    product = models.ForeignKey("catalog.Product", null=True, on_delete=models.PROTECT)
    variant = models.ForeignKey(
        "catalog.ProductVariant", null=True, on_delete=models.PROTECT
    )
    batch = models.ForeignKey("inventory.Batch", null=True, on_delete=models.PROTECT)
    version = models.ForeignKey(
        "food_profiles.FoodProfileVersion", null=True, on_delete=models.PROTECT
    )
    receipt = models.ForeignKey(
        "inventory.Receipt", null=True, on_delete=models.PROTECT
    )
    location = models.ForeignKey(
        "inventory.Location", null=True, on_delete=models.PROTECT
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~Q(
                    product=None,
                    variant=None,
                    batch=None,
                    version=None,
                    receipt=None,
                    location=None,
                ),
                name="recall_rule_nonempty",
            ),
            models.UniqueConstraint(
                fields=[
                    "incident",
                    "revision",
                    "product",
                    "variant",
                    "batch",
                    "version",
                    "receipt",
                    "location",
                ],
                nulls_distinct=False,
                name="recall_unique_rule_revision",
            ),
        ]


class Event(Record):
    incident = models.ForeignKey(Incident, on_delete=models.PROTECT)
    actor = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    action = models.CharField(max_length=24)
    reason = models.CharField(max_length=250)
    evidence = models.CharField(max_length=300, blank=True)
    key = models.CharField(max_length=100)
    fingerprint = models.CharField(max_length=64)
    rule = models.ForeignKey(Rule, null=True, on_delete=models.PROTECT)
    posting = models.OneToOneField(
        "inventory.Operation", null=True, on_delete=models.PROTECT
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["actor", "key"], name="recall_actor_key"),
            models.UniqueConstraint(
                fields=["incident", "revision"], name="recall_event_revision"
            ),
        ]


class Restriction(models.Model):
    rule = models.OneToOneField(Rule, primary_key=True, on_delete=models.PROTECT)
    started = models.ForeignKey(Event, on_delete=models.PROTECT, related_name="+")
    retired = models.ForeignKey(
        Event, null=True, on_delete=models.PROTECT, related_name="+"
    )


class Impact(models.Model):
    restriction = models.ForeignKey(Restriction, on_delete=models.PROTECT)
    balance = models.ForeignKey("inventory.Balance", on_delete=models.PROTECT)
    physical_at_match = models.PositiveBigIntegerField()
    stop = models.OneToOneField("inventory.EligibilityStop", on_delete=models.PROTECT)
    released = models.ForeignKey(
        Event, null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["restriction", "balance"], name="recall_unique_balance_impact"
            ),
        ]


class Notice(models.Model):
    event = models.OneToOneField(Event, primary_key=True, on_delete=models.PROTECT)
    delivered_at = models.DateTimeField(null=True)

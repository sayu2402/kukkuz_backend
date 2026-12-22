from uuid import uuid4

from django.db import models


class Completeness(models.TextChoices):
    UNKNOWN = "unknown"
    VERIFIED = "verified"
    NOT_APPLICABLE = "not_applicable"


FOOD_COMPLETENESS_CHOICES = Completeness.choices


class Diet(models.TextChoices):
    UNKNOWN = "unknown"
    VEGETARIAN = "vegetarian"
    NON_VEGETARIAN = "non_vegetarian"


class FoodProfile(models.Model):
    product = models.OneToOneField(
        "catalog.Product", primary_key=True, on_delete=models.PROTECT
    )


class FoodProfileVersion(models.Model):
    class State(models.TextChoices):
        DRAFT = "draft"
        SUBMITTED = "submitted"
        APPROVED = "approved"
        REJECTED = "rejected"
        SUPERSEDED = "superseded"
        REVOKED = "revoked"

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    profile = models.ForeignKey(
        FoodProfile, on_delete=models.PROTECT, related_name="versions"
    )
    predecessor = models.ForeignKey("self", null=True, on_delete=models.PROTECT)
    number = models.PositiveIntegerField()
    revision = models.PositiveBigIntegerField(default=1)
    state = models.CharField(max_length=12, choices=State.choices, default=State.DRAFT)
    synthetic = models.BooleanField(default=False)
    legal_name = models.CharField(max_length=160, blank=True)
    regulatory_classification = models.CharField(max_length=160, blank=True)
    language = models.CharField(max_length=2, default="en")
    diet = models.CharField(max_length=16, choices=Diet.choices, default=Diet.UNKNOWN)
    ingredients_status = models.CharField(
        max_length=16, choices=Completeness.choices, default=Completeness.UNKNOWN
    )
    nutrition_status = models.CharField(
        max_length=16, choices=Completeness.choices, default=Completeness.UNKNOWN
    )
    handling_status = models.CharField(
        max_length=16, choices=Completeness.choices, default=Completeness.UNKNOWN
    )
    handling_instructions = models.TextField(blank=True)
    applicability_notes = models.JSONField(default=dict, blank=True)
    internal_notes = models.TextField(blank=True)
    checklist = models.CharField(max_length=48, blank=True)
    reviewed_scope_revision = models.PositiveBigIntegerField(null=True)
    valid_until = models.DateTimeField(null=True)
    created_by = models.ForeignKey(
        "staff.StaffIdentity", on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    discarded_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "number"], name="food_version_number_unique"
            ),
            models.UniqueConstraint(
                fields=["id", "profile"], name="food_version_product_identity"
            ),
            models.UniqueConstraint(
                fields=["profile"],
                condition=models.Q(
                    state__in=["draft", "submitted"], discarded_at__isnull=True
                ),
                name="food_one_working_version",
            ),
            models.UniqueConstraint(
                fields=["profile"],
                condition=models.Q(state="approved"),
                name="food_one_current_approval",
            ),
            models.CheckConstraint(
                condition=models.Q(number__gt=0, revision__gt=0),
                name="food_version_positive_numbers",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    state__in=[
                        "draft",
                        "submitted",
                        "approved",
                        "rejected",
                        "superseded",
                        "revoked",
                    ]
                ),
                name="food_valid_state",
            ),
            models.CheckConstraint(
                condition=models.Q(state="draft")
                | models.Q(reviewed_scope_revision__isnull=False),
                name="food_review_scope_required",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    state__in=["draft", "submitted", "rejected"],
                    valid_until__isnull=True,
                )
                | models.Q(
                    state__in=["approved", "revoked", "superseded"],
                    valid_until__isnull=False,
                ),
                name="food_approval_validity_required",
            ),
        ]
        indexes = [
            models.Index(
                fields=["state", "created_at", "id"], name="food_review_queue_idx"
            )
        ]


class IngredientDeclaration(models.Model):
    version = models.ForeignKey(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="ingredients"
    )
    position = models.PositiveSmallIntegerField()
    parent_position = models.PositiveSmallIntegerField(null=True)
    name = models.CharField(max_length=160)
    additive_class = models.CharField(max_length=80, blank=True)
    additive_ins = models.CharField(max_length=20, blank=True)
    declared_percentage = models.DecimalField(max_digits=8, decimal_places=5, null=True)
    percentage_basis = models.CharField(max_length=6, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "position"], name="food_unique_ingredient_position"
            ),
            models.CheckConstraint(
                condition=models.Q(position__gt=0)
                & (
                    models.Q(parent_position__isnull=True)
                    | models.Q(
                        parent_position__lt=models.F("position"), parent_position__gt=0
                    )
                ),
                name="food_ingredient_order",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    declared_percentage__isnull=True, percentage_basis=""
                )
                | models.Q(
                    declared_percentage__isnull=False,
                    declared_percentage__gt=0,
                    declared_percentage__lte=100,
                    percentage_basis__in=["weight", "volume"],
                ),
                name="food_ingredient_percent_basis",
            ),
        ]


class AllergenReference(models.Model):
    code = models.SlugField(primary_key=True, max_length=32)
    label = models.CharField(max_length=80)
    citation = models.URLField(max_length=400)
    effective_from = models.DateField()
    effective_until = models.DateField(null=True)


class AllergenDeclaration(models.Model):
    class Status(models.TextChoices):
        UNKNOWN = "unknown"
        CONTAINS = "contains"
        MAY_CONTAIN = "may_contain"
        CONFIRMED_ABSENT = "confirmed_absent"
        NOT_APPLICABLE = "not_applicable"

    version = models.ForeignKey(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="allergens"
    )
    reference = models.ForeignKey(AllergenReference, on_delete=models.PROTECT)
    status = models.CharField(max_length=17, choices=Status.choices)
    label = models.CharField(max_length=80)
    rationale = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ["reference_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "reference"], name="food_unique_allergen"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=[
                        "unknown",
                        "contains",
                        "may_contain",
                        "confirmed_absent",
                        "not_applicable",
                    ]
                ),
                name="food_valid_allergen_status",
            ),
        ]


class NutritionPanel(models.Model):
    version = models.OneToOneField(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="nutrition"
    )
    basis = models.CharField(max_length=11)
    serving_quantity = models.DecimalField(max_digits=10, decimal_places=3)
    serving_unit = models.CharField(max_length=2)
    preparation = models.CharField(max_length=180, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    serving_quantity__gt=0,
                    serving_unit__in=["g", "ml"],
                    basis__in=["per_100_g", "per_100_ml", "per_pack"],
                ),
                name="food_valid_nutrition_basis",
            )
        ]


class NutrientValue(models.Model):
    version = models.ForeignKey(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="nutrients"
    )
    code = models.SlugField(max_length=32)
    amount = models.DecimalField(max_digits=12, decimal_places=5)
    unit = models.CharField(max_length=4)
    qualifier = models.CharField(max_length=12, default="exact")
    rda_percent = models.DecimalField(max_digits=10, decimal_places=4, null=True)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "code"], name="food_unique_nutrient"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    amount__gte=0,
                    unit__in=["g", "mg", "ug", "kcal"],
                    qualifier__in=["exact", "at_most"],
                )
                & (models.Q(rda_percent__isnull=True) | models.Q(rda_percent__gte=0)),
                name="food_valid_nutrient_amount",
            ),
        ]


class StorageRule(models.Model):
    version = models.ForeignKey(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="storage_rules"
    )
    scope = models.CharField(max_length=10)
    duration = models.PositiveIntegerField()
    duration_unit = models.CharField(max_length=6)
    starts_at = models.CharField(max_length=11)
    date_mark = models.CharField(max_length=11)
    min_celsius = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    max_celsius = models.DecimalField(max_digits=5, decimal_places=2, null=True)
    instructions = models.CharField(max_length=500)

    class Meta:
        ordering = ["scope"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "scope"], name="food_unique_storage_scope"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    duration__gt=0,
                    duration_unit__in=["hours", "days", "months"],
                    date_mark__in=["use_by", "expiry", "best_before", "none"],
                )
                & (
                    models.Q(min_celsius__isnull=True)
                    | models.Q(max_celsius__isnull=True)
                    | models.Q(min_celsius__lte=models.F("max_celsius"))
                )
                & (
                    models.Q(
                        scope="unopened",
                        starts_at__in=["manufacture", "packing"],
                        date_mark__in=["use_by", "expiry"],
                    )
                    | models.Q(scope="opened", starts_at="opening", date_mark="none")
                ),
                name="food_valid_storage_range",
            ),
        ]


class VariantLabel(models.Model):
    version = models.ForeignKey(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="labels"
    )
    variant = models.ForeignKey("catalog.ProductVariant", on_delete=models.PROTECT)
    panel = models.ForeignKey(
        "catalog.ProductMedia", null=True, on_delete=models.PROTECT
    )
    artwork_revision = models.CharField(max_length=100)
    principal_panel_cm2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True
    )
    package_surface_cm2 = models.DecimalField(
        max_digits=10, decimal_places=2, null=True
    )
    drained_weight_g = models.DecimalField(max_digits=10, decimal_places=3, null=True)
    servings_per_pack = models.DecimalField(max_digits=9, decimal_places=3, null=True)
    imported = models.BooleanField(null=True)
    country_of_origin = models.CharField(max_length=100, blank=True)
    consumer_care = models.CharField(max_length=500, blank=True)
    label_statements = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["variant_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "variant"], name="food_one_label_per_sku"
            ),
            models.CheckConstraint(
                condition=models.Q(principal_panel_cm2__gt=0)
                | models.Q(principal_panel_cm2__isnull=True),
                name="food_positive_panel_area",
            ),
            models.CheckConstraint(
                condition=models.Q(package_surface_cm2__gt=0)
                | models.Q(package_surface_cm2__isnull=True),
                name="food_positive_pack_area",
            ),
            models.CheckConstraint(
                condition=models.Q(drained_weight_g__gt=0)
                | models.Q(drained_weight_g__isnull=True),
                name="food_positive_drained_weight",
            ),
        ]


class LabelParty(models.Model):
    version = models.ForeignKey(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="parties"
    )
    label = models.ForeignKey(
        VariantLabel, on_delete=models.PROTECT, related_name="parties"
    )
    role = models.CharField(max_length=14)
    legal_name = models.CharField(max_length=160)
    address = models.CharField(max_length=500)
    registration_number = models.CharField(max_length=32, blank=True)

    class Meta:
        ordering = ["role"]
        constraints = [
            models.UniqueConstraint(
                fields=["label", "role"], name="food_unique_label_party"
            )
        ]


class EvidenceKind(models.TextChoices):
    FORMULATION = "formulation"
    ALLERGEN = "allergen"
    NUTRITION = "nutrition"
    SHELF_LIFE = "shelf_life"
    PACKAGING = "packaging"
    ARTWORK = "artwork"
    LICENSING = "licensing"
    CLASSIFICATION = "classification"
    QUALIFIED_REVIEW = "qualified_review"


class EvidenceReference(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    version = models.ForeignKey(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="evidence"
    )
    variant = models.ForeignKey(
        "catalog.ProductVariant", null=True, on_delete=models.PROTECT
    )
    kind = models.CharField(max_length=18, choices=EvidenceKind.choices)
    locator = models.CharField(max_length=500)
    document_revision = models.CharField(max_length=100)
    issuer = models.CharField(max_length=160)
    reviewer_name = models.CharField(max_length=160, blank=True)
    reviewer_qualification = models.CharField(max_length=250, blank=True)
    issued_on = models.DateField()
    review_by = models.DateField(null=True)
    scope_notes = models.CharField(max_length=1000, blank=True)

    class Meta:
        ordering = ["kind", "id"]
        indexes = [
            models.Index(
                fields=["issuer", "document_revision"], name="food_evidence_issuer_idx"
            )
        ]


class FoodDecision(models.Model):
    version = models.ForeignKey(
        FoodProfileVersion, on_delete=models.PROTECT, related_name="decisions"
    )
    actor = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)
    action = models.CharField(max_length=12)
    reason = models.CharField(max_length=250, blank=True)
    evidence = models.ForeignKey(EvidenceReference, null=True, on_delete=models.PROTECT)
    verification_reference = models.CharField(max_length=500, blank=True)
    correlation_id = models.UUIDField(default=uuid4)
    occurred_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["version", "-id"], name="food_decision_history_idx")
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "action"], name="food_unique_lifecycle_action"
            )
        ]


FOOD_VERSION_STATES = FoodProfileVersion.State.choices

from django.urls import reverse
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers as s

from . import models as m


class StrictInput(s.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict) and data.keys() - self.fields.keys():
            raise s.ValidationError(
                {"non_field_errors": ["Unexpected request fields."]}
            )
        return super().to_internal_value(data)


class FoodRevision(StrictInput):
    expected_revision = s.IntegerField(min_value=1, max_value=2**63 - 1)
    expected_catalog_revision = s.IntegerField(min_value=1, max_value=2**63 - 1)


class NewVersion(StrictInput):
    expected_catalog_revision = s.IntegerField(min_value=1, max_value=2**63 - 1)
    predecessor_id = s.UUIDField(required=False)
    synthetic = s.BooleanField(required=False, default=False)


class DecisionInput(FoodRevision):
    reason = s.CharField(max_length=250)


class ApprovalInput(DecisionInput):
    valid_until = s.DateTimeField()
    qualified_evidence_id = s.UUIDField(required=False)
    verification_reference = s.CharField(max_length=500, required=False)


class Ingredient(s.ModelSerializer):
    percentage_basis = s.ChoiceField(
        choices=["weight", "volume"], allow_blank=True, required=False
    )

    class Meta:
        model = m.IngredientDeclaration
        fields = (
            "position",
            "parent_position",
            "name",
            "additive_class",
            "additive_ins",
            "declared_percentage",
            "percentage_basis",
        )

    def validate(self, attrs):
        if bool(attrs.get("percentage_basis")) != (
            attrs.get("declared_percentage") is not None
        ):
            raise s.ValidationError(
                "Supply a percentage and its measurement basis together."
            )
        if (
            attrs.get("declared_percentage") is not None
            and not 0 < attrs["declared_percentage"] <= 100
        ):
            raise s.ValidationError(
                {
                    "declared_percentage": "Use a percentage greater than 0 and at most 100."
                }
            )
        return attrs


class Allergen(s.ModelSerializer):
    reference_id = s.SlugField(max_length=32)
    label = s.CharField(max_length=80, required=False, allow_blank=True)

    class Meta:
        model = m.AllergenDeclaration
        fields = ("reference_id", "status", "label", "rationale")


class Nutrient(s.ModelSerializer):
    unit = s.ChoiceField(choices=["g", "mg", "ug", "kcal"])
    qualifier = s.ChoiceField(choices=["exact", "at_most"], required=False)

    class Meta:
        model = m.NutrientValue
        fields = ("code", "amount", "unit", "qualifier", "rda_percent")


class Nutrition(s.ModelSerializer):
    basis = s.ChoiceField(choices=["per_100_g", "per_100_ml", "per_pack"])
    serving_unit = s.ChoiceField(choices=["g", "ml"])
    nutrients = Nutrient(many=True, source="version.nutrients", max_length=40)

    class Meta:
        model = m.NutritionPanel
        fields = (
            "basis",
            "serving_quantity",
            "serving_unit",
            "preparation",
            "nutrients",
        )

    def validate_serving_quantity(self, value):
        if value <= 0:
            raise s.ValidationError("Serving quantity must be positive.")
        return value


class Storage(s.ModelSerializer):
    scope = s.ChoiceField(choices=["unopened", "opened"])
    duration_unit = s.ChoiceField(choices=["hours", "days", "months"])
    starts_at = s.ChoiceField(choices=["manufacture", "packing", "opening"])
    date_mark = s.ChoiceField(choices=["use_by", "expiry", "none"])

    class Meta:
        model = m.StorageRule
        fields = (
            "scope",
            "duration",
            "duration_unit",
            "starts_at",
            "date_mark",
            "min_celsius",
            "max_celsius",
            "instructions",
        )

    def validate(self, attrs):
        opened = attrs["scope"] == "opened"
        if opened != (attrs["starts_at"] == "opening") or opened != (
            attrs["date_mark"] == "none"
        ):
            raise s.ValidationError(
                "The starting event and date marking must match the storage scope."
            )
        lower, upper = attrs.get("min_celsius"), attrs.get("max_celsius")
        if attrs["duration"] < 1 or (
            lower is not None and upper is not None and lower > upper
        ):
            raise s.ValidationError(
                "Use a positive duration and ordered temperature bounds."
            )
        return attrs


class Party(s.ModelSerializer):
    role = s.ChoiceField(
        choices=[
            "brand_owner",
            "manufacturer",
            "packer",
            "marketer",
            "importer",
            "seller",
            "bottler",
        ]
    )

    class Meta:
        model = m.LabelParty
        fields = ("role", "legal_name", "address", "registration_number")


class Label(s.ModelSerializer):
    variant_id = s.UUIDField()
    panel_id = s.UUIDField(allow_null=True, required=False)
    label_statements = s.ListField(
        child=s.CharField(max_length=300), max_length=20, required=False
    )
    parties = Party(many=True, max_length=10)

    class Meta:
        model = m.VariantLabel
        fields = (
            "variant_id",
            "panel_id",
            "artwork_revision",
            "principal_panel_cm2",
            "package_surface_cm2",
            "drained_weight_g",
            "servings_per_pack",
            "imported",
            "country_of_origin",
            "consumer_care",
            "label_statements",
            "parties",
        )

    def validate(self, attrs):
        for field in (
            "principal_panel_cm2",
            "package_surface_cm2",
            "servings_per_pack",
            "drained_weight_g",
        ):
            if attrs.get(field) is not None and attrs[field] <= 0:
                raise s.ValidationError({field: "Use a positive value."})
        panel, surface = attrs.get("principal_panel_cm2"), attrs.get(
            "package_surface_cm2"
        )
        if panel is not None and surface is not None and panel > surface:
            raise s.ValidationError(
                {"principal_panel_cm2": "The panel cannot exceed the pack surface."}
            )
        return attrs


class DraftInput(FoodRevision):
    legal_name = s.CharField(max_length=160, allow_blank=True, required=False)
    regulatory_classification = s.CharField(
        max_length=160, allow_blank=True, required=False
    )
    language = s.ChoiceField(choices=["en", "hi"], required=False)
    diet = s.ChoiceField(choices=m.Diet.choices, required=False)
    ingredients_status = s.ChoiceField(choices=m.Completeness.choices, required=False)
    nutrition_status = s.ChoiceField(choices=m.Completeness.choices, required=False)
    handling_status = s.ChoiceField(choices=m.Completeness.choices, required=False)
    handling_instructions = s.CharField(
        max_length=2000, allow_blank=True, required=False
    )
    applicability_notes = s.DictField(child=s.CharField(max_length=500), required=False)
    internal_notes = s.CharField(max_length=2000, allow_blank=True, required=False)
    ingredients = Ingredient(many=True, max_length=100, required=False)
    allergens = Allergen(many=True, max_length=40, required=False)
    nutrition = Nutrition(allow_null=True, required=False)
    storage_rules = Storage(many=True, max_length=2, required=False)
    labels = Label(many=True, max_length=100, required=False)

    def validate(self, attrs):
        if not attrs.keys() - {"expected_revision", "expected_catalog_revision"}:
            raise s.ValidationError("Supply at least one draft section.")
        return attrs


class Evidence(s.ModelSerializer):
    variant_id = s.UUIDField(required=False, allow_null=True)

    class Meta:
        model = m.EvidenceReference
        fields = (
            "id",
            "variant_id",
            "kind",
            "locator",
            "document_revision",
            "issuer",
            "reviewer_name",
            "reviewer_qualification",
            "issued_on",
            "review_by",
            "scope_notes",
        )
        read_only_fields = ("id",)

    def validate(self, attrs):
        if attrs.get("review_by") and attrs["review_by"] <= attrs["issued_on"]:
            raise s.ValidationError(
                {"review_by": "Use a date after the document issue date."}
            )
        if attrs["kind"] == m.EvidenceKind.QUALIFIED_REVIEW and not (
            attrs.get("reviewer_name") and attrs.get("reviewer_qualification")
        ):
            raise s.ValidationError(
                "Identify the qualified reviewer and their credential or professional qualification."
            )
        return attrs


class EvidenceInput(FoodRevision):
    evidence = Evidence(many=True, max_length=200)


class EvidenceList(s.Serializer):
    revision = s.IntegerField()
    evidence = Evidence(many=True)
    internal_notes = s.CharField()
    applicability_notes = s.DictField(child=s.CharField())


class VersionSummary(s.ModelSerializer):
    class Meta:
        model = m.FoodProfileVersion
        fields = (
            "id",
            "number",
            "revision",
            "state",
            "synthetic",
            "legal_name",
            "predecessor_id",
            "reviewed_scope_revision",
            "valid_until",
            "created_at",
        )


class StaffVersion(VersionSummary):
    ingredients = Ingredient(many=True)
    allergens = Allergen(many=True)
    nutrition = Nutrition(allow_null=True)
    storage_rules = Storage(many=True)
    labels = Label(many=True)

    class Meta(VersionSummary.Meta):
        fields = (
            *VersionSummary.Meta.fields,
            "regulatory_classification",
            "language",
            "diet",
            "ingredients_status",
            "nutrition_status",
            "handling_status",
            "handling_instructions",
            "ingredients",
            "allergens",
            "nutrition",
            "storage_rules",
            "labels",
            "checklist",
        )


class AllergenCode(s.ModelSerializer):
    class Meta:
        model = m.AllergenReference
        fields = ("code", "label", "citation", "effective_from", "effective_until")


class DecisionHistory(s.ModelSerializer):
    class Meta:
        model = m.FoodDecision
        fields = (
            "id",
            "version_id",
            "actor_id",
            "action",
            "correlation_id",
            "occurred_at",
        )


class PublicAllergen(s.Serializer):
    reference_id = s.SlugField()
    status = s.ChoiceField(choices=["contains", "may_contain"])
    label = s.CharField()


class PublicFood(s.Serializer):
    id = s.UUIDField()
    legal_name = s.CharField()
    language = s.CharField()
    diet = s.ChoiceField(choices=m.Diet.choices)
    ingredients_status = s.ChoiceField(choices=m.Completeness.choices)
    nutrition_status = s.ChoiceField(choices=m.Completeness.choices)
    handling_status = s.ChoiceField(choices=m.Completeness.choices)
    ingredients = Ingredient(many=True)
    allergens = s.SerializerMethodField()
    nutrition = Nutrition(allow_null=True)
    storage_rules = Storage(many=True)
    handling_instructions = s.CharField()

    @extend_schema_field(PublicAllergen(many=True))
    def get_allergens(self, version):
        visible = version.allergens.filter(status__in=["contains", "may_contain"])
        return PublicAllergen(visible, many=True).data


class PublicLabel(s.Serializer):
    variant_id = s.UUIDField()
    net_weight_g = s.SerializerMethodField()
    servings_per_pack = s.DecimalField(max_digits=9, decimal_places=3, allow_null=True)
    drained_weight_g = s.DecimalField(max_digits=10, decimal_places=3, allow_null=True)
    country_of_origin = s.CharField()
    consumer_care = s.CharField()
    label_statements = s.ListField(child=s.CharField())
    parties = Party(many=True)
    panel_url = s.SerializerMethodField()

    def get_net_weight_g(self, label) -> str:
        milligrams = label.variant.net_weight_mg
        return f"{milligrams // 1000}.{milligrams % 1000:03d}"

    def get_panel_url(self, label) -> str | None:
        if label.panel_id is None:
            return None
        return reverse(
            "catalog-public:media-content",
            kwargs={"slug": label.variant.product.slug, "media_id": label.panel_id},
        )


class PublicVariantFood(s.Serializer):
    food_information = PublicFood()
    label = PublicLabel()

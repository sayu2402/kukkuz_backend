from datetime import datetime, time
from decimal import Decimal

from django.db.models import Max
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from . import models as m

CHECKLIST = "IN-retail-2026-12-v1"
NUTRIENT_UNITS = {
    "energy": "kcal",
    "protein": "g",
    "carbohydrate": "g",
    "total-sugars": "g",
    "added-sugars": "g",
    "total-fat": "g",
    "saturated-fat": "g",
    "trans-fat": "g",
    "cholesterol": "mg",
    "sodium": "mg",
}
BASE_NUTRIENTS = {
    "energy",
    "protein",
    "carbohydrate",
    "total-sugars",
    "added-sugars",
    "total-fat",
    "sodium",
}
RDA_NUTRIENTS = {
    "energy",
    "total-fat",
    "added-sugars",
    "sodium",
    "saturated-fat",
    "trans-fat",
}
VERSION_FIELDS = (
    "legal_name",
    "regulatory_classification",
    "language",
    "diet",
    "ingredients_status",
    "nutrition_status",
    "handling_status",
    "handling_instructions",
    "applicability_notes",
    "internal_notes",
)
SECTIONS = {
    "ingredients": m.IngredientDeclaration,
    "allergens": m.AllergenDeclaration,
    "storage_rules": m.StorageRule,
    "nutrients": m.NutrientValue,
}


def distinct(items: list[dict], field: str, section: str) -> None:
    if len({item[field] for item in items}) != len(items):
        raise ValidationError({section: [f"Each {field} must be unique."]})


def active_references():
    today = timezone.localdate()
    return m.AllergenReference.objects.filter(effective_from__lte=today).exclude(
        effective_until__lte=today
    )


def create_version(profile: m.FoodProfile, actor, *, synthetic: bool, predecessor=None):
    number = profile.versions.aggregate(last=Max("number"))["last"] or 0
    copied = (
        {name: getattr(predecessor, name) for name in VERSION_FIELDS}
        if predecessor
        else {}
    )
    draft = profile.versions.create(
        number=number + 1,
        created_by=actor,
        synthetic=synthetic,
        predecessor=predecessor,
        **copied,
    )
    if predecessor:
        for section, model in SECTIONS.items():
            model.objects.bulk_create(
                model(version=draft, **row)
                for row in content_values(getattr(predecessor, section))
            )
        panel = m.NutritionPanel.objects.filter(version=predecessor)
        for row in content_values(panel):
            m.NutritionPanel.objects.create(version=draft, **row)
        for label in predecessor.labels.prefetch_related("parties"):
            copied_label = draft.labels.create(**row_values(label))
            for party in label.parties.all():
                m.LabelParty.objects.create(
                    version=draft, label=copied_label, **row_values(party, "label_id")
                )
    return draft


def row_values(record, *exclude):
    return {
        field.attname: getattr(record, field.attname)
        for field in record._meta.concrete_fields
        if not field.primary_key and field.attname not in {"version_id", *exclude}
    }


def content_values(queryset):
    return (row_values(record) for record in queryset.all())


def validate_ingredients(rows: list[dict]) -> None:
    distinct(rows, "position", "ingredients")
    positions = {row["position"] for row in rows}
    for row in rows:
        parent = row.get("parent_position")
        if row["position"] < 1 or (
            parent is not None
            and (parent not in positions or parent >= row["position"])
        ):
            raise ValidationError(
                {
                    "ingredients": [
                        "Use positive positions and an earlier declared compound parent."
                    ]
                }
            )


def validate_allergens(rows: list[dict]) -> None:
    distinct(rows, "reference_id", "allergens")
    references = active_references().in_bulk()
    for row in rows:
        code = row["reference_id"]
        if code not in references:
            raise ValidationError(
                {"allergens": ["Use active allergen reference codes."]}
            )
        if row["status"] in {"confirmed_absent", "not_applicable"} and not row.get(
            "rationale"
        ):
            raise ValidationError(
                {
                    "allergens": [
                        "Document confirmed absence and applicability decisions."
                    ]
                }
            )
        if (
            code == "gluten-cereal"
            and row["status"] in {"contains", "may_contain"}
            and not row.get("label")
        ):
            raise ValidationError(
                {"allergens": ["Name the cereal in the declaration."]}
            )
        row["label"] = row.get("label") or references[code].label


def validate_nutrition(panel: dict, nutrients: list[dict]) -> None:
    distinct(nutrients, "code", "nutrition")
    amounts = {row["code"]: row["amount"] for row in nutrients}
    for row in nutrients:
        code, unit = row["code"], row["unit"]
        if row["amount"] < 0 or (
            row.get("rda_percent") is not None and row["rda_percent"] < 0
        ):
            raise ValidationError(
                {
                    "nutrition": [
                        "Nutrient amounts and RDA percentages must be nonnegative."
                    ]
                }
            )
        if code in NUTRIENT_UNITS and NUTRIENT_UNITS[code] != unit:
            raise ValidationError(
                {"nutrition": ["Use the documented unit for each declared nutrient."]}
            )
        if row.get("qualifier") == "at_most" and code not in {
            "saturated-fat",
            "trans-fat",
        }:
            raise ValidationError(
                {
                    "nutrition": [
                        "The upper-limit qualifier is supported for saturated and trans fat."
                    ]
                }
            )
    for included, total in (
        ("added-sugars", "total-sugars"),
        ("total-sugars", "carbohydrate"),
        ("saturated-fat", "total-fat"),
        ("trans-fat", "total-fat"),
    ):
        if (
            included in amounts
            and total in amounts
            and amounts[included] > amounts[total]
        ):
            raise ValidationError(
                {"nutrition": [f"{included} cannot exceed {total} on the same basis."]}
            )
    expected_unit = {"per_100_g": "g", "per_100_ml": "ml"}.get(panel["basis"])
    if expected_unit and panel["serving_unit"] != expected_unit:
        raise ValidationError(
            {"nutrition": ["Use a serving unit matching the reviewed basis."]}
        )


def replace_labels(version, rows, variants, panels) -> None:
    distinct(rows, "variant_id", "labels")
    for row in rows:
        variant = variants.get(row["variant_id"])
        panel = row.get("panel_id")
        if variant is None or (panel is not None and panels.get(panel) != variant.pk):
            raise ValidationError(
                {
                    "labels": [
                        "Select an active product variant and its own active panel image."
                    ]
                }
            )
        if (
            row.get("drained_weight_g") is not None
            and row["drained_weight_g"] * 1000 > variant.net_weight_mg
        ):
            raise ValidationError(
                {"labels": ["Drained weight cannot exceed net weight."]}
            )
        distinct(row["parties"], "role", "labels")
    version.parties.all().delete()
    version.labels.all().delete()
    for row in rows:
        parties = row.pop("parties")
        label = version.labels.create(**row)
        m.LabelParty.objects.bulk_create(
            m.LabelParty(version=version, label=label, **party) for party in parties
        )


def edit_draft(
    version: m.FoodProfileVersion, values: dict, variants: dict, panels: dict
) -> None:
    values = values.copy()
    if "ingredients" in values:
        validate_ingredients(values["ingredients"])
    if "allergens" in values:
        validate_allergens(values["allergens"])
    if "storage_rules" in values:
        distinct(values["storage_rules"], "scope", "storage_rules")
    if "nutrition" in values:
        panel = values.pop("nutrition")
        m.NutritionPanel.objects.filter(version=version).delete()
        if panel is not None:
            values["nutrients"] = panel.pop("version")["nutrients"]
            validate_nutrition(panel, values["nutrients"])
            m.NutritionPanel.objects.create(version=version, **panel)
        else:
            values["nutrients"] = []
    if "labels" in values:
        replace_labels(version, values.pop("labels"), variants, panels)
    for section, model in SECTIONS.items():
        if section in values:
            getattr(version, section).all().delete()
            model.objects.bulk_create(
                model(version=version, **item) for item in values.pop(section)
            )
    for field, value in values.items():
        setattr(version, field, value)
    version.revision += 1
    version.save(update_fields=[*values, "revision", "updated_at"])


def replace_evidence(version, rows, variants) -> None:
    today = timezone.localdate()
    for item in rows:
        variant_id = item.get("variant_id")
        if item["issued_on"] > today or (
            variant_id is not None and variant_id not in variants
        ):
            raise ValidationError(
                {
                    "evidence": [
                        "Use issued documents and active variants of this product."
                    ]
                }
            )
    version.evidence.all().delete()
    m.EvidenceReference.objects.bulk_create(
        m.EvidenceReference(version=version, **item) for item in rows
    )
    version.revision += 1
    version.save(update_fields=["revision", "updated_at"])


def covered(version, variants, panels) -> bool:
    labels = {label.variant_id: label for label in version.labels.all()}
    return (
        bool(variants)
        and labels.keys() == variants.keys()
        and all(
            (version.synthetic and label.panel_id is None)
            or panels.get(label.panel_id) == label.variant_id
            for label in labels.values()
        )
    )


def commercial_label_errors(version, variants) -> list[str]:
    failures = []
    for label in version.labels.prefetch_related("parties"):
        roles = {
            party.role for party in label.parties.all() if party.registration_number
        }
        if (
            not {"brand_owner", "manufacturer", "seller"} <= roles
            or not label.consumer_care
        ):
            failures.append(
                "Supply verified business roles, license declarations and consumer-care details for every SKU."
            )
        if label.imported is None or (
            label.imported and (not label.country_of_origin or "importer" not in roles)
        ):
            failures.append(
                "Resolve import status and applicable origin and importer declarations."
            )
        if not label.principal_panel_cm2 or not label.package_surface_cm2:
            failures.append(
                "Record the principal panel and package surface areas for every SKU."
            )
        variant = variants.get(label.variant_id)
        if (
            variant
            and label.drained_weight_g
            and label.drained_weight_g * 1000 > variant.net_weight_mg
        ):
            failures.append("Reviewed drained weight exceeds the current net weight.")
    return sorted(set(failures))


def validate_ready(version, variants, panels) -> None:
    errors = {}
    if not covered(version, variants, panels):
        errors["labels"] = [
            "Cover every active SKU with its own reviewed label and applicable panel image."
        ]
    if (
        not version.legal_name
        or not version.regulatory_classification
        or version.diet == m.Diet.UNKNOWN
    ):
        errors["classification"] = [
            "Resolve food name, regulatory category and dietary marking."
        ]
    for field in ("ingredients", "nutrition", "handling"):
        status = getattr(version, f"{field}_status")
        if status == m.Completeness.UNKNOWN or (
            status == m.Completeness.NOT_APPLICABLE
            and not version.applicability_notes.get(field)
        ):
            errors[field] = [
                "Verify the declaration or document the applicable exemption."
            ]
    if (
        version.ingredients_status == m.Completeness.VERIFIED
        and not version.ingredients.exists()
    ):
        errors["ingredients"] = ["Supply the reviewed ingredient declaration."]
    elif (
        version.ingredients_status == m.Completeness.NOT_APPLICABLE
        and version.ingredients.exists()
    ):
        errors["ingredients"] = [
            "Resolve the exemption and the supplied ingredient declaration before submission."
        ]
    if (
        version.handling_status == m.Completeness.VERIFIED
        and not version.handling_instructions
    ):
        errors["handling"] = ["Supply reviewed handling instructions."]
    elif (
        version.handling_status == m.Completeness.NOT_APPLICABLE
        and version.handling_instructions
    ):
        errors["handling"] = [
            "Resolve the exemption and the supplied handling instructions before submission."
        ]
    if not version.storage_rules.filter(scope="unopened").exists():
        errors["storage_rules"] = [
            "Supply a validated unopened storage and shelf-life rule."
        ]
    if version.nutrition_status == m.Completeness.VERIFIED:
        panel = m.NutritionPanel.objects.filter(version=version).first()
        nutrients = {row.code: row for row in version.nutrients.all()}
        mandatory = BASE_NUTRIENTS.copy()
        if not version.synthetic and not version.applicability_notes.get(
            "fat_threshold"
        ):
            mandatory.update({"saturated-fat", "trans-fat"})
            if (
                version.diet == m.Diet.NON_VEGETARIAN
                and not version.applicability_notes.get("cholesterol")
            ):
                mandatory.add("cholesterol")
        if (
            not panel
            or mandatory - nutrients.keys()
            or (
                not version.synthetic
                and any(
                    nutrients[code].rda_percent is None
                    for code in RDA_NUTRIENTS & nutrients.keys()
                )
            )
        ):
            errors["nutrition"] = [
                "Supply the applicable nutrition panel, required values and approved serving information."
            ]
        elif panel.basis == "per_pack" and (
            panel.serving_unit != "g"
            or any(
                Decimal(variant.net_weight_mg) != panel.serving_quantity * 1000
                for variant in variants.values()
            )
        ):
            errors["nutrition"] = [
                "The single-pack measurement basis must match the reviewed SKU weights."
            ]
        elif (
            not version.synthetic
            and version.labels.filter(servings_per_pack__isnull=True).exists()
        ):
            errors["nutrition"] = ["Record servings per pack for every active SKU."]
    elif version.nutrition_status == m.Completeness.NOT_APPLICABLE and (
        m.NutritionPanel.objects.filter(version=version).exists()
        or version.nutrients.exists()
    ):
        errors["nutrition"] = [
            "Resolve the exemption and the supplied nutrition declaration before submission."
        ]
    if not version.synthetic:
        expected = set(active_references().values_list("pk", flat=True))
        present = set(
            version.allergens.exclude(status="unknown").values_list(
                "reference_id", flat=True
            )
        )
        if expected != present:
            errors["allergens"] = [
                "Resolve every applicable regulated allergen, including cross-contact."
            ]
        if label_errors := commercial_label_errors(version, variants):
            errors.setdefault("labels", []).extend(label_errors)
        ground = set(
            version.evidence.filter(variant_id=None).values_list("kind", flat=True)
        )
        required = {
            "formulation",
            "allergen",
            "shelf_life",
            "classification",
            "licensing",
            "qualified_review",
        }
        if version.nutrition_status == m.Completeness.VERIFIED:
            required.add("nutrition")
        scoped = set(
            version.evidence.exclude(variant_id=None).values_list("kind", "variant_id")
        )
        if required - ground or any(
            (kind, variant_id) not in scoped
            for kind in ("artwork", "packaging")
            for variant_id in variants
        ):
            errors["evidence"] = [
                "Supply version-scoped technical evidence and packaging and artwork evidence per SKU."
            ]
        if version.evidence.filter(review_by__lte=timezone.localdate()).exists():
            errors["evidence"] = ["Replace evidence past its review date."]
    if errors:
        raise ValidationError(errors)


def check_validity(version, valid_until) -> None:
    if valid_until <= timezone.now():
        raise ValidationError(
            {"valid_until": ["The expiration must be in the future."]}
        )
    due = (
        version.evidence.exclude(review_by=None)
        .order_by("review_by")
        .values_list("review_by", flat=True)
        .first()
    )
    if due and valid_until > timezone.make_aware(datetime.combine(due, time.min)):
        raise ValidationError(
            {
                "valid_until": [
                    "Approval cannot outlast the earliest evidence review date."
                ]
            }
        )

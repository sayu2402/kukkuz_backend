from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from apps.catalog.services import food_workflow
from apps.food_profiles.models import FoodProfileVersion

State = FoodProfileVersion.State


def draft_values(product):
    return {
        "legal_name": "Synthetic verification sample",
        "regulatory_classification": "Synthetic test class",
        "diet": "vegetarian",
        "ingredients_status": "verified",
        "nutrition_status": "verified",
        "handling_status": "verified",
        "handling_instructions": "Synthetic fixture only",
        "ingredients": [{"name": "Synthetic ingredient A", "position": 1}],
        "nutrition": {
            "basis": "per_100_g",
            "serving_quantity": Decimal("10"),
            "serving_unit": "g",
            "version": {
                "nutrients": [
                    {"code": code, "amount": Decimal(amount), "unit": unit}
                    for code, amount, unit in (
                        ("energy", "20", "kcal"),
                        ("protein", "1", "g"),
                        ("carbohydrate", "4", "g"),
                        ("total-sugars", "1", "g"),
                        ("added-sugars", "0", "g"),
                        ("total-fat", "0", "g"),
                        ("sodium", "5", "mg"),
                    )
                ]
            },
        },
        "storage_rules": [
            {
                "scope": "unopened",
                "duration": 1,
                "duration_unit": "days",
                "starts_at": "packing",
                "date_mark": "use_by",
                "instructions": "Synthetic fixture only",
            }
        ],
        "labels": [
            {"variant_id": variant.pk, "artwork_revision": "fixture-1", "parties": []}
            for variant in product.variants.filter(archived_at=None)
        ],
    }


def submitted_fixture(product, session):
    product.refresh_from_db()
    version = food_workflow.create(
        session, product.pk, product.revision, synthetic=True
    )
    version = food_workflow.edit(
        session,
        product.pk,
        version.pk,
        version.revision,
        product.revision,
        changes=draft_values(product),
    )
    return food_workflow.review(
        session,
        product.pk,
        version.pk,
        State.SUBMITTED,
        version.revision,
        product.revision,
    )


def approve_fixture(product, session):
    version = submitted_fixture(product, session)
    return food_workflow.review(
        session,
        product.pk,
        version.pk,
        State.APPROVED,
        version.revision,
        product.revision,
        reason="Synthetic review",
        valid_until=timezone.now() + timedelta(days=1),
    )

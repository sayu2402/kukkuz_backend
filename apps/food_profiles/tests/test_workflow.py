from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import UUID

from django.db import IntegrityError, connection, transaction
from django.db.models import F, Value
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.catalog.models import CatalogAuditEvent, Product, ProductVariant
from apps.catalog.services import food_workflow, publication
from apps.catalog.services.catalog import CatalogConflict
from apps.catalog.tests.helpers import BASE, PUBLIC, CatalogTestCase
from apps.staff.models import StaffIdentity
from apps.staff.tests.helpers import create_staff, session_for

from .. import models
from .helpers import approve_fixture, draft_values, submitted_fixture

State = models.FoodProfileVersion.State


class FoodWorkflowTests(CatalogTestCase):
    def setUp(self):
        super().setUp()
        self.item, self.sku, self.media = self.draft_ready()
        self.record = Product.objects.get(pk=self.item["id"])
        self.path = f"products/{self.record.pk}/food-profiles/versions/"

    def revisions(self, draft):
        return {
            "expected_revision": draft["revision"],
            "expected_catalog_revision": self.revision(self.item)["expected_revision"],
        }

    def create_draft(self, **kwargs):
        revision = self.revision(self.item)["expected_revision"]
        return self.write(
            self.path,
            {"expected_catalog_revision": revision, "synthetic": True, **kwargs},
            201,
        )["data"]

    def test_staff_crud_stale_revision_discard_and_forbidden_customer(self):
        draft = self.create_draft()
        path = self.path + f"{draft['id']}/"
        changed = self.write(
            path,
            {**self.revisions(draft), "legal_name": "Synthetic draft"},
            200,
            method="patch",
        )["data"]
        self.write(
            path,
            {**self.revisions(draft), "legal_name": "Stale change"},
            409,
            method="patch",
        )
        self.write(
            path,
            {**self.revisions(changed), "legal_name": "No CSRF"},
            403,
            method="patch",
            csrf=False,
        )
        self.envelope(APIClient().get(BASE + path), 403)
        self.assertEqual(
            self.envelope(self.client.get(BASE + self.path), 200)["data"]["count"], 1
        )
        token = self.client.get(BASE.replace("catalog/", "") + "csrf/").json()["data"][
            "csrf_token"
        ]
        self.assertEqual(
            self.client.delete(
                BASE + path + "?" + urlencode(self.revisions(changed)),
                HTTP_X_CSRFTOKEN=token,
            ).status_code,
            204,
        )
        self.envelope(self.client.get(BASE + path), 404)
        self.assertEqual(self.create_draft()["number"], 2)

    def test_reject_and_fork_preserve_previous_version(self):
        version = submitted_fixture(self.record, self.session)
        path = self.path + f"{version.pk}/"
        body = {
            "expected_revision": version.revision,
            "expected_catalog_revision": self.record.revision,
        }
        self.write(path, {**body, "legal_name": "Must reject"}, 409, method="patch")
        self.write(path + "reject/", {**body, "reason": "Synthetic decision"}, 200)
        successor = self.create_draft(predecessor_id=str(version.pk))
        self.assertEqual(successor["legal_name"], "Synthetic verification sample")
        self.assertEqual(successor["predecessor_id"], str(version.pk))
        version.refresh_from_db()
        self.assertEqual(version.state, State.REJECTED)

    def test_ingredient_allergen_nutrition_storage_and_label_validation(self):
        draft = self.create_draft()
        path = self.path + f"{draft['id']}/"
        invalid = [
            {
                "ingredients": [
                    {"position": 1, "parent_position": 2, "name": "Synthetic parent"}
                ]
            },
            {"allergens": [{"reference_id": "fish", "status": "confirmed_absent"}]},
            {
                "allergens": [
                    {"reference_id": "invented-reference", "status": "contains"}
                ]
            },
            {
                "nutrition": {
                    "basis": "per_100_g",
                    "serving_quantity": "20",
                    "serving_unit": "g",
                    "nutrients": [
                        {"code": "total-sugars", "amount": "1.001", "unit": "g"},
                        {"code": "added-sugars", "amount": "2.001", "unit": "g"},
                    ],
                }
            },
            {
                "storage_rules": [
                    {
                        "scope": "opened",
                        "duration": 1,
                        "duration_unit": "days",
                        "starts_at": "manufacture",
                        "date_mark": "none",
                        "instructions": "Synthetic",
                    }
                ]
            },
            {
                "labels": [
                    {
                        "variant_id": self.sku["id"],
                        "panel_id": self.media["id"],
                        "artwork_revision": "Synthetic",
                        "parties": [],
                    }
                ]
            },
        ]
        for change in invalid:
            with self.subTest(section=list(change)):
                self.write(
                    path, {**self.revisions(draft), **change}, 400, method="patch"
                )
        self.write(path + "submit/", self.revisions(draft), 400)
        self.assertEqual(
            self.envelope(self.client.get(BASE + path), 200)["data"]["revision"], 1
        )
        valid = self.write(
            path,
            {
                **self.revisions(draft),
                "allergens": [
                    {"reference_id": "fish", "status": "unknown"},
                    {
                        "reference_id": "soy",
                        "status": "confirmed_absent",
                        "rationale": "Synthetic exercise",
                    },
                ],
            },
            200,
            method="patch",
        )
        self.assertEqual(
            [entry["status"] for entry in valid["data"]["allergens"]],
            ["unknown", "confirmed_absent"],
        )

    def test_submitted_and_approved_records_are_sealed_in_postgres(self):
        version = approve_fixture(self.record, self.session)
        ingredient = version.ingredients.get()
        operations = [
            lambda: models.FoodProfileVersion.objects.filter(pk=version.pk).update(
                legal_name="Private edit"
            ),
            lambda: models.IngredientDeclaration.objects.filter(
                pk=ingredient.pk
            ).update(name="Changed"),
            lambda: version.ingredients.create(position=2, name="Changed"),
            lambda: version.ingredients.filter(pk=ingredient.pk).delete(),
            lambda: version.decisions.filter(action=State.APPROVED).update(
                reason="Changed"
            ),
            lambda: models.FoodProfileVersion.objects.filter(pk=version.pk).update(
                valid_until=timezone.now()
            ),
        ]
        for op in operations:
            with self.assertRaises(IntegrityError), transaction.atomic():
                op()

    def test_approval_roles_and_commercial_missing_evidence(self):
        operator = APIClient(enforce_csrf_checks=True)
        session_for(create_staff(StaffIdentity.Role.OPERATOR), operator)
        version = submitted_fixture(self.record, self.session)
        approval = {
            "expected_revision": version.revision,
            "expected_catalog_revision": self.record.revision,
            "reason": "Synthetic",
            "valid_until": (timezone.now() + timedelta(days=1)).isoformat(),
        }
        self.write(self.path + f"{version.pk}/approve/", approval, 403, client=operator)
        self.write(self.path + f"{version.pk}/approve/", approval, 200)
        self.assertTrue(
            CatalogAuditEvent.objects.get(action="food_approval_review").details[
                "self_approved"
            ]
        )

        draft = self.create_draft(synthetic=False)
        incomplete = draft_values(self.record)
        incomplete.pop("nutrition")
        changed = self.write(
            self.path + f"{draft['id']}/",
            {**self.revisions(draft), **incomplete},
            200,
            method="patch",
        )["data"]
        error = self.write(
            self.path + f"{draft['id']}/submit/", self.revisions(changed), 400
        )
        self.assertIn("evidence", error["errors"])

    def test_wrong_product_binding_and_label_coverage_fail_closed(self):
        another, _, _ = self.draft_ready(
            "another-synthetic", self.category("second-food-category")
        )
        foreign = self.approve_food(another)
        route = f"products/{self.record.pk}/submit/"
        self.write(route, {**self.revision(self.item), **foreign}, 409)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Product.objects.filter(pk=self.record.pk).update(
                food_profile_version_id=foreign["food_profile_version_id"]
            )
        approved = self.approve_food(self.item)
        self.variant_for_scope_change()
        self.write(route, {**self.revision(self.item), **approved}, 409)

    def variant_for_scope_change(self):
        ProductVariant.objects.create(
            product=self.record,
            sku="SYNTHETIC-NEW-PACK",
            label="Synthetic pack",
            net_weight_value=50,
            net_weight_unit="g",
            packaging_type="pouch",
        )

    def test_public_binding_revocation_and_evidence_privacy(self):
        draft = self.create_draft()
        path = self.path + f"{draft['id']}/"
        label_image = self.image(self.item, variant_id=self.sku["id"])
        token = "private-fixture://example.invalid/evidence"
        updated = self.write(
            path + "evidence/",
            {
                **self.revisions(draft),
                "evidence": [
                    {
                        "kind": "formulation",
                        "locator": token,
                        "document_revision": "fixture-v1",
                        "issuer": "Synthetic supplier",
                        "issued_on": timezone.localdate().isoformat(),
                    }
                ],
            },
            200,
            method="put",
        )["data"]
        version = models.FoodProfileVersion.objects.get(pk=draft["id"])
        values = draft_values(self.record)
        values["labels"][0]["panel_id"] = UUID(label_image["id"])
        values["internal_notes"] = "Private synthetic notes"
        version = food_workflow.edit(
            self.session,
            self.record.pk,
            version.pk,
            updated["revision"],
            self.revision(self.item)["expected_revision"],
            changes=values,
        )
        self.record.refresh_from_db()
        version = food_workflow.review(
            self.session,
            self.record.pk,
            version.pk,
            State.SUBMITTED,
            version.revision,
            self.record.revision,
        )
        version = food_workflow.review(
            self.session,
            self.record.pk,
            version.pk,
            State.APPROVED,
            version.revision,
            self.record.revision,
            valid_until=timezone.now() + timedelta(days=1),
        )
        route = f"products/{self.record.pk}/"
        for operation in ("submit", "publish"):
            self.write(
                route + operation + "/",
                {
                    **self.revision(self.item),
                    "food_profile_version_id": str(version.pk),
                },
                200,
            )

        url = PUBLIC + f"products/{self.item['slug']}/"
        image_urls = [
            url + f"media/{image['id']}/content/" for image in (self.media, label_image)
        ]
        client = APIClient()
        manager = APIClient()
        session_for(create_staff(StaffIdentity.Role.MANAGER), manager)
        self.envelope(manager.get(BASE + path + "evidence/"), 403)
        for endpoint in (
            url,
            url + "food-information/",
            url + f"variants/{self.sku['id']}/food-information/",
        ):
            response = client.get(endpoint)
            self.envelope(response, 200)
            for private in (
                token,
                "Synthetic supplier",
                "Private synthetic notes",
                "created_by",
                "verification_reference",
            ):
                self.assertNotIn(private, response.content.decode())
        for endpoint in image_urls:
            image_response = client.get(endpoint)
            self.assertEqual(image_response.status_code, 200)
            self.assertEqual(image_response.headers["Cache-Control"], "no-store")
            self.assertTrue(b"".join(image_response.streaming_content))
        with patch(
            "apps.catalog.selectors.Now", return_value=Value(version.valid_until)
        ):
            self.envelope(client.get(image_urls[0]), 404)
        self.write(
            path + "revoke/",
            {
                "expected_revision": version.revision,
                "expected_catalog_revision": self.revision(self.item)[
                    "expected_revision"
                ],
                "reason": "Synthetic incident",
            },
            200,
        )
        for endpoint in [
            url,
            url + "food-information/",
            url + "variants/",
            url + f"variants/{self.sku['id']}/",
            url + f"variants/{self.sku['id']}/food-information/",
            *image_urls,
        ]:
            self.envelope(client.get(endpoint), 404)
        for endpoint in (PUBLIC + "categories/", PUBLIC + "products/?q=synthetic"):
            self.assertEqual(
                self.envelope(client.get(endpoint), 200)["data"]["count"], 0
            )
        binding = CatalogAuditEvent.objects.get(action="product_food_unbound")
        self.assertEqual(
            binding.correlation_id,
            version.decisions.get(action=State.REVOKED).correlation_id,
        )

    def test_supersession_unbinds_without_automatically_republishing(self):
        self.publish(self.item)
        self.record.refresh_from_db()
        prior = self.record.food_profile_version
        next_version = approve_fixture(self.record, self.session)
        prior.refresh_from_db()
        self.record.refresh_from_db()
        self.assertEqual(prior.state, State.SUPERSEDED)
        self.assertEqual(next_version.state, State.APPROVED)
        self.assertIsNone(self.record.food_profile_version_id)
        self.assertEqual(self.record.status, Product.State.DRAFT)
        self.envelope(APIClient().get(PUBLIC + f"products/{self.item['slug']}/"), 404)

    def test_commercial_approval_requires_qualified_evidence_and_distinct_owner(self):
        panel = self.image(self.item, variant_id=self.sku["id"])
        self.record.refresh_from_db()
        version = food_workflow.create(
            self.session, self.record.pk, self.record.revision, synthetic=False
        )
        values = draft_values(self.record)
        values["allergens"] = [
            {
                "reference_id": code,
                "status": "confirmed_absent",
                "rationale": "Synthetic test evidence",
            }
            for code in models.AllergenReference.objects.values_list("pk", flat=True)
        ]
        nutrients = values["nutrition"]["version"]["nutrients"]
        nutrients.extend(
            {"code": code, "amount": 0, "unit": "g"}
            for code in ("saturated-fat", "trans-fat")
        )
        for nutrient in nutrients:
            nutrient["rda_percent"] = 0
        values["labels"][0].update(
            panel_id=UUID(panel["id"]),
            principal_panel_cm2=20,
            package_surface_cm2=50,
            imported=False,
            servings_per_pack=10,
            consumer_care="Synthetic contact",
            parties=[
                {
                    "role": role,
                    "legal_name": "Synthetic party",
                    "address": "Synthetic address",
                    "registration_number": "0" * 14,
                }
                for role in ("manufacturer", "brand_owner", "seller")
            ],
        )
        version = food_workflow.edit(
            self.session,
            self.record.pk,
            version.pk,
            version.revision,
            self.record.revision,
            changes=values,
        )
        evidence = [
            {
                "kind": kind,
                "locator": "fixture://example.invalid/qualified-review",
                "issuer": "Synthetic issuer",
                "document_revision": "fixture",
                "issued_on": timezone.localdate(),
                "variant_id": (
                    UUID(self.sku["id"]) if kind in {"artwork", "packaging"} else None
                ),
                "reviewer_name": "Synthetic reviewer",
                "reviewer_qualification": "Synthetic qualification",
            }
            for kind in models.EvidenceKind.values
        ]
        version = food_workflow.edit(
            self.session,
            self.record.pk,
            version.pk,
            version.revision,
            self.record.revision,
            evidence=evidence,
        )
        contributor = create_staff()
        version = food_workflow.edit(
            session_for(contributor),
            self.record.pk,
            version.pk,
            version.revision,
            self.record.revision,
            changes={"internal_notes": "Synthetic contributor"},
        )
        version = food_workflow.review(
            self.session,
            self.record.pk,
            version.pk,
            State.SUBMITTED,
            version.revision,
            self.record.revision,
        )
        approval = {
            "expected_revision": version.revision,
            "expected_catalog_revision": self.record.revision,
            "reason": "Synthetic decision",
            "valid_until": (timezone.now() + timedelta(days=1)).isoformat(),
            "qualified_evidence_id": str(
                version.evidence.get(kind="qualified_review").pk
            ),
            "verification_reference": "fixture://example.invalid/independent-verification",
        }
        route = self.path + f"{version.pk}/approve/"
        self.write(route, approval, 400)
        with self.assertRaises(IntegrityError), transaction.atomic():
            models.FoodProfileVersion.objects.filter(pk=version.pk).update(
                state=State.APPROVED,
                revision=F("revision") + 1,
                valid_until=timezone.now() + timedelta(days=1),
            )
            models.FoodDecision.objects.create(
                version=version,
                actor=contributor,
                action=State.APPROVED,
                evidence_id=approval["qualified_evidence_id"],
                verification_reference=approval["verification_reference"],
            )
        version.refresh_from_db()
        self.assertEqual(version.state, State.SUBMITTED)
        independent = APIClient(enforce_csrf_checks=True)
        session_for(create_staff(), independent)
        self.write(
            route, {**approval, "verification_reference": ""}, 400, client=independent
        )
        self.write(route, approval, 200, client=independent)
        with self.assertRaises(CatalogConflict):
            publication.transition(
                self.session,
                self.record.pk,
                publication.Action.SUBMIT,
                self.record.revision,
                food_profile_version_id=version.pk,
            )

    def test_sealed_revision_and_reviewed_scope_cannot_be_rewritten(self):
        self.publish(self.item)
        self.record.refresh_from_db()
        version = self.record.food_profile_version
        with (
            self.assertRaises(IntegrityError),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "UPDATE food_profiles_foodprofileversion SET revision = revision + 1 WHERE id = %s",
                [version.pk],
            )
        Product.objects.filter(pk=self.record.pk).update(
            description="Synthetic catalog correction"
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            Product.objects.filter(pk=self.record.pk).update(
                food_scope_revision=version.reviewed_scope_revision
            )
        self.envelope(APIClient().get(PUBLIC + f"products/{self.item['slug']}/"), 404)

    def test_expired_and_disabled_synthetic_approvals_cannot_publish(self):
        binding = self.approve_food(self.item)
        path = f"products/{self.item['id']}/"
        self.write(path + "submit/", {**self.revision(self.item), **binding}, 200)
        version = models.FoodProfileVersion.objects.get(
            pk=binding["food_profile_version_id"]
        )
        with patch(
            "apps.catalog.services.food_workflow.timezone", wraps=timezone
        ) as approval_clock:
            approval_clock.now.return_value = version.valid_until
            self.write(path + "publish/", {**self.revision(self.item), **binding}, 409)
        self.write(path + "publish/", {**self.revision(self.item), **binding}, 200)
        with override_settings(
            CATALOG_SYNTHETIC_PUBLICATION=False, CATALOG_COMMERCIAL_PUBLICATION=True
        ):
            self.envelope(
                APIClient().get(PUBLIC + f"products/{self.item['slug']}/"), 404
            )

    def test_replacement_and_unbinding_roll_back_on_audit_failure(self):
        self.publish(self.item)
        self.record.refresh_from_db()
        prior = self.record.food_profile_version
        replacement = submitted_fixture(self.record, self.session)
        publish = CatalogAuditEvent.objects.get(action="product_publish")
        binding = CatalogAuditEvent.objects.get(action="product_food_bound")
        self.assertEqual(publish.correlation_id, binding.correlation_id)
        audit_count = CatalogAuditEvent.objects.count()
        real_audit = food_workflow.audit

        def failing_audit(actor, action, subject, **details):
            if action == "food_approved":
                raise RuntimeError("Synthetic audit write failure")
            real_audit(actor, action, subject, **details)

        with patch.object(food_workflow, "audit", side_effect=failing_audit):
            with self.assertRaisesMessage(
                RuntimeError, "Synthetic audit write failure"
            ):
                food_workflow.review(
                    self.session,
                    self.record.pk,
                    replacement.pk,
                    State.APPROVED,
                    replacement.revision,
                    self.record.revision,
                    valid_until=timezone.now() + timedelta(days=1),
                )
        self.record.refresh_from_db()
        prior.refresh_from_db()
        replacement.refresh_from_db()
        self.assertEqual(self.record.food_profile_version_id, prior.pk)
        self.assertEqual(prior.state, State.APPROVED)
        self.assertEqual(replacement.state, State.SUBMITTED)
        self.assertFalse(replacement.decisions.filter(action="approved").exists())
        self.assertEqual(CatalogAuditEvent.objects.count(), audit_count)

    def test_submission_rejects_nutrition_exemption_with_a_supplied_panel(self):
        version = food_workflow.create(
            self.session, self.record.pk, self.record.revision, synthetic=True
        )
        values = draft_values(self.record)
        values.update(
            nutrition_status="not_applicable",
            applicability_notes={"nutrition": "Synthetic exemption"},
        )
        version = food_workflow.edit(
            self.session,
            self.record.pk,
            version.pk,
            version.revision,
            self.record.revision,
            changes=values,
        )
        response = self.write(
            self.path + f"{version.pk}/submit/",
            {
                "expected_revision": version.revision,
                "expected_catalog_revision": self.record.revision,
            },
            400,
        )
        self.assertIn("nutrition", response["errors"])

    @override_settings(API_DOCS_ENABLED=True)
    def test_openapi_public_and_staff_food_contract(self):
        paths = self.client.get(
            "/api/v1/schema/", HTTP_ACCEPT="application/vnd.oai.openapi+json"
        ).json()["paths"]
        staff = BASE + "products/{product_id}/food-profiles/versions/{version_id}/"
        for method, suffix in (
            ("patch", ""),
            ("delete", ""),
            ("post", "approve/"),
            ("put", "evidence/"),
        ):
            operation = paths[staff + suffix][method]
            self.assertIn(
                "X-CSRFToken",
                {parameter["name"] for parameter in operation["parameters"]},
            )
            self.assertEqual(operation["security"], [{"staffSession": []}])
        self.assertNotIn(
            "security", paths[PUBLIC + "products/{slug}/food-information/"]["get"]
        )

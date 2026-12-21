from django.db import IntegrityError, transaction
from django.test import override_settings
from rest_framework.test import APIClient

from ..models import CatalogAuditEvent, Category, ProductVariant
from .helpers import BASE, PUBLIC, CatalogTestCase


class CatalogCrudTests(CatalogTestCase):
    def test_category_list_update_revision_archive_and_slug_reservation(self):
        category = self.category()
        path = f"categories/{category['id']}/"
        self.write(
            path,
            {"expected_revision": 1, "name": "Updated synthetic"},
            200,
            method="patch",
        )
        self.write(path, {"expected_revision": 1, "name": "Stale"}, 409, method="patch")
        self.write(
            path, {"expected_revision": 2, "slug": "renamed"}, 400, method="patch"
        )
        self.assertEqual(self.client.get(BASE + path).json()["data"]["revision"], 2)
        self.write(
            path + "archive/",
            {"expected_revision": 2, "reason": "Synthetic archive"},
            200,
        )
        self.write("categories/", {"slug": category["slug"], "name": "Duplicate"}, 409)
        self.assertEqual(
            self.client.get(BASE + "categories/").json()["data"]["count"], 0
        )
        self.assertEqual(
            self.client.get(BASE + "categories/?include_archived=true").json()["data"][
                "count"
            ],
            1,
        )

    def test_category_dependencies_and_product_archival_hold_identifiers(self):
        category = self.category()
        product = self.product(category_ids=[category["id"]])
        self.write(
            f"categories/{category['id']}/archive/",
            {"expected_revision": 1, "reason": "Referenced"},
            409,
        )
        path = f"products/{product['id']}/"
        self.write(
            path, {**self.revision(product), "name": "Revised"}, 200, method="patch"
        )
        self.write(
            path, {**self.revision(product), "status": "published"}, 400, method="patch"
        )
        self.write(
            path + "archive/", {**self.revision(product), "reason": "Fixture"}, 200
        )
        self.write(
            f"categories/{category['id']}/archive/",
            {"expected_revision": 1, "reason": "Unreferenced by live products"},
            200,
        )
        self.write("products/", {"slug": product["slug"], "name": "Duplicate"}, 409)
        self.assertEqual(
            self.client.get(BASE + "products/?include_archived=true").json()["data"][
                "count"
            ],
            1,
        )

    def test_variant_precision_range_global_sku_and_wrong_parent(self):
        product = self.product()
        other = self.product("other")
        variant = self.variant(product, value="0.001", unit="kg")
        self.assertEqual(
            ProductVariant.objects.get(pk=variant["id"]).net_weight_mg, 1000
        )
        self.variant(other, status=409)
        for value, unit in [
            ("0.0001", "kg"),
            ("5000.001", "g"),
            ("0.999", "g"),
            (1, "g"),
            ("1", "oz"),
        ]:
            with self.subTest(value=value, unit=unit):
                self.variant(product, "INVALID", value=value, unit=unit, status=400)
        self.variant(product, "UPPER-LIMIT", value="5", unit="kg")
        path = f"products/{product['id']}/variants/{variant['id']}/"
        self.write(
            path, {**self.revision(product), "label": "Revised"}, 200, method="patch"
        )
        self.assertEqual(
            self.client.get(
                BASE + f"products/{other['id']}/variants/{variant['id']}/"
            ).status_code,
            404,
        )
        self.write(
            path + "archive/", {**self.revision(product), "reason": "Fixture"}, 200
        )
        self.variant(other, status=409)

    def test_database_guards_reserve_slug_and_sku_and_reject_invalid_weight(self):
        category = self.category()
        product = self.product()
        variant = self.variant(product)
        for model, pk, field in [
            (Category, category["id"], {"slug": "other"}),
            (ProductVariant, variant["id"], {"sku": "OTHER"}),
            (ProductVariant, variant["id"], {"net_weight_value": 0}),
        ]:
            with self.assertRaises(IntegrityError), transaction.atomic():
                model.objects.filter(pk=pk).update(**field)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Category.objects.get(pk=category["id"]).delete()


class PublicationTests(CatalogTestCase):
    def test_approval_and_withdrawal_control_public_eligibility_and_freeze_variant(
        self,
    ):
        product, variant, media = self.draft_ready()
        public = APIClient()
        detail = PUBLIC + f"products/{product['slug']}/"
        self.envelope(public.get(detail), 404)
        self.publish(product)
        payload = self.envelope(public.get(detail), 200)["data"]
        self.assertNotIn("source_reference", payload)
        self.assertNotIn("published_by", payload)
        self.assertEqual(payload["primary_image"]["id"], media["id"])
        self.assertTrue(
            CatalogAuditEvent.objects.get(action="product_publish").details[
                "self_approved"
            ]
        )
        self.write(
            f"products/{product['id']}/",
            {**self.revision(product), "description": "New"},
            409,
            method="patch",
        )
        self.write(
            f"products/{product['id']}/withdraw/",
            {**self.revision(product), "reason": "Synthetic withdrawal"},
            200,
        )
        self.envelope(public.get(detail), 404)
        path = f"products/{product['id']}/variants/{variant['id']}/"
        self.write(
            path,
            {**self.revision(product), "packaging_type": "pouch"},
            409,
            method="patch",
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProductVariant.objects.filter(pk=variant["id"]).update(net_weight_value=200)

    def test_draft_requires_readiness_and_legal_transitions(self):
        product = self.product(category_ids=[])
        path = f"products/{product['id']}/"
        self.write(path + "publish/", self.revision(product), 409)
        failure = self.write(path + "submit/", self.revision(product), 400)
        self.assertEqual(set(failure["errors"]), {"category_ids", "variants", "media"})
        self.assertFalse(
            CatalogAuditEvent.objects.filter(action="product_publish").exists()
        )

    def test_default_production_policy_denies_publish_and_hides_published_rows(self):
        product, _, _ = self.draft_ready()
        path = f"products/{product['id']}/"
        binding = self.approve_food(product)
        self.write(path + "submit/", {**self.revision(product), **binding}, 200)
        with override_settings(CATALOG_SYNTHETIC_PUBLICATION=False):
            self.write(path + "publish/", {**self.revision(product), **binding}, 409)
        self.write(path + "publish/", {**self.revision(product), **binding}, 200)
        with override_settings(CATALOG_SYNTHETIC_PUBLICATION=False):
            self.envelope(APIClient().get(PUBLIC + f"products/{product['slug']}/"), 404)
            self.assertEqual(
                APIClient().get(PUBLIC + "categories/").json()["data"]["count"], 0
            )

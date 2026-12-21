from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.catalog import selectors
from apps.catalog.models import Category, Product, ProductMedia, ProductVariant
from apps.catalog.services import catalog, food_workflow, publication
from apps.catalog.services.catalog import CatalogConflict
from apps.staff.tests.helpers import create_staff, session_for

from .helpers import State, approve_fixture, submitted_fixture


@override_settings(CATALOG_SYNTHETIC_PUBLICATION=True)
class FoodConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.sessions = [session_for(create_staff()) for _ in range(2)]
        self.product = Product.objects.create(
            name="Synthetic fixture",
            slug="food-race",
            description="Fixture",
            source_reference="Fixture",
        )
        self.product.categories.add(
            Category.objects.create(name="Fixture", slug="race-category")
        )
        ProductVariant.objects.create(
            product=self.product,
            sku="FOOD-RACE",
            label="Fixture",
            net_weight_value=50,
            net_weight_unit="g",
            packaging_type="jar",
        )
        ProductMedia.objects.create(
            product=self.product,
            storage_key="images/00000000000000000000000000000000.png",
            content_type="image/png",
            byte_size=50,
            width=8,
            height=8,
            alt_text="Fixture",
            is_primary=True,
        )
        self.prior = approve_fixture(self.product, self.sessions[0])
        publication.transition(
            self.sessions[0],
            self.product.pk,
            publication.Action.SUBMIT,
            self.product.revision,
            food_profile_version_id=self.prior.pk,
        )
        self.product.refresh_from_db()

    def race(self, operation):
        barrier = Barrier(2)

        def invoke(index):
            try:
                barrier.wait(timeout=10)
                operation(index)
                return "success"
            except CatalogConflict:
                return "conflict"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            return list(workers.map(invoke, range(2), timeout=20))

    def publish(self, session):
        publication.transition(
            session,
            self.product.pk,
            publication.Action.PUBLISH,
            self.product.revision,
            food_profile_version_id=self.prior.pk,
        )

    def revoke(self, session):
        food_workflow.review(
            session,
            self.product.pk,
            self.prior.pk,
            State.REVOKED,
            self.prior.revision,
            self.product.revision,
            reason="Synthetic revocation",
        )

    def test_publish_races_revocation_without_exposing_revoked_food(self):
        operations = [self.publish, self.revoke]
        self.assertCountEqual(
            self.race(lambda i: operations[i](self.sessions[i])),
            ["success", "conflict"],
        )
        self.product.refresh_from_db()
        self.prior.refresh_from_db()
        if self.prior.state == State.APPROVED:
            self.assertTrue(
                selectors.public_products().filter(pk=self.product.pk).exists()
            )
            self.revoke(self.sessions[1])
        self.assertFalse(
            selectors.public_products().filter(pk=self.product.pk).exists()
        )
        self.product.refresh_from_db()
        self.assertIsNone(self.product.food_profile_version_id)

    def test_publish_races_replacement_approval_without_switching_binding(self):
        replacement = submitted_fixture(self.product, self.sessions[1])

        def approve(session):
            food_workflow.review(
                session,
                self.product.pk,
                replacement.pk,
                State.APPROVED,
                replacement.revision,
                self.product.revision,
                valid_until=timezone.now() + timedelta(days=1),
            )

        operations = [self.publish, approve]
        self.assertCountEqual(
            self.race(lambda i: operations[i](self.sessions[i])),
            ["success", "conflict"],
        )
        self.product.refresh_from_db()
        replacement.refresh_from_db()
        if replacement.state == State.SUBMITTED:
            self.assertEqual(self.product.food_profile_version_id, self.prior.pk)
            approve(self.sessions[1])
        self.product.refresh_from_db()
        self.assertIsNone(self.product.food_profile_version_id)
        self.assertFalse(
            selectors.public_products().filter(pk=self.product.pk).exists()
        )

    def test_catalog_copy_edit_races_approval_and_invalidates_the_old_scope(self):
        publication.transition(
            self.sessions[0],
            self.product.pk,
            publication.Action.RETURN,
            self.product.revision,
            reason="Synthetic revision",
        )
        replacement = submitted_fixture(self.product, self.sessions[1])

        def edit(session):
            catalog.change_product(
                session,
                self.product.pk,
                self.product.revision,
                {"description": "Changed after submission"},
            )

        def approve(session):
            food_workflow.review(
                session,
                self.product.pk,
                replacement.pk,
                State.APPROVED,
                replacement.revision,
                self.product.revision,
                valid_until=timezone.now() + timedelta(days=1),
            )

        operations = [edit, approve]
        self.assertEqual(
            self.race(lambda i: operations[i](self.sessions[i]))[0], "success"
        )
        self.product.refresh_from_db()
        self.assertEqual(self.product.description, "Changed after submission")
        with self.assertRaises(CatalogConflict):
            publication.transition(
                self.sessions[0],
                self.product.pk,
                publication.Action.SUBMIT,
                self.product.revision,
                food_profile_version_id=replacement.pk,
            )

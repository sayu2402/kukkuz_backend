from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

from django.db import connections
from django.test import TransactionTestCase

from apps.staff.tests.helpers import create_staff, session_for

from ..models import CatalogAuditEvent, Product, ProductMedia, ProductVariant
from ..services import catalog, media


class CatalogConcurrencyTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.sessions = [session_for(create_staff()), session_for(create_staff())]
        self.product = Product.objects.create(name="Synthetic", slug="synthetic")
        self.other = Product.objects.create(name="Second synthetic", slug="second")

    def race(self, operation):
        gate = Barrier(2)

        def contender(index):
            try:
                gate.wait(timeout=10)
                operation(index)
                return "ok"
            except catalog.CatalogConflict:
                return "conflict"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(contender, range(2), timeout=20))

    def test_concurrent_global_sku_is_reserved_once(self):
        products = [self.product, self.other]
        values = {
            "sku": "SYNTHETIC-RACE",
            "label": "Fixture",
            "net_weight_value": Decimal("100"),
            "net_weight_unit": "g",
            "packaging_type": "jar",
        }
        results = self.race(
            lambda index: catalog.create_variant(
                self.sessions[index], products[index].pk, 1, values
            )
        )
        self.assertCountEqual(results, ["ok", "conflict"])
        self.assertEqual(ProductVariant.objects.count(), 1)
        self.assertEqual(
            CatalogAuditEvent.objects.filter(action="variant_created").count(), 1
        )

    def test_concurrent_primary_updates_require_a_current_revision(self):
        images = [
            ProductMedia.objects.create(
                product=self.product,
                storage_key=f"images/{index:032x}.png",
                content_type="image/png",
                byte_size=100,
                width=8,
                height=8,
                alt_text="Fixture",
            )
            for index in range(2)
        ]
        outcomes = self.race(
            lambda index: media.make_primary(
                self.sessions[index], self.product.pk, images[index].pk, 1
            )
        )
        self.assertCountEqual(outcomes, ["ok", "conflict"])
        self.assertEqual(ProductMedia.objects.filter(is_primary=True).count(), 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.revision, 2)

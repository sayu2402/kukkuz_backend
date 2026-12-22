from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.db import connection, connections, transaction
from django.test import TransactionTestCase

from apps.catalog.models import Product, ProductVariant
from apps.staff.tests.helpers import create_staff, session_for

from .. import models as m
from .. import services


class ConcurrentInventoryTests(TransactionTestCase):
    def setUp(self):
        self.session = session_for(create_staff())
        product = Product.objects.create(name="Synthetic race", slug="inventory-race")
        variant = ProductVariant.objects.create(
            product=product,
            sku="INVENTORY-RACE",
            label="Synthetic",
            net_weight_value=50,
            net_weight_unit="g",
            packaging_type="jar",
        )
        self.batch = m.Batch.objects.create(
            variant=variant, source_key="test", original_lot_code="001", lot_key="001"
        )
        self.location = m.Location.objects.create(
            code="inventory-race", name="Synthetic", timezone="UTC"
        )

    def race(self, keys, sessions, source_lines):
        barrier = Barrier(2)

        def receive(index):
            try:
                barrier.wait(timeout=10)
                return services.execute(
                    sessions[index],
                    "receive",
                    keys[index],
                    dict(
                        batch_id=self.batch.pk,
                        location_id=self.location.pk,
                        expected_revision=1,
                        source_document="synthetic-race",
                        source_line=source_lines[index],
                        quantity=5,
                        reason="Synthetic race",
                    ),
                )[1]
            except services.InventoryConflict:
                return "conflict"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(receive, range(2), timeout=30))

    def test_simultaneous_identical_key_posts_once(self):
        self.assertCountEqual(
            self.race(("retry", "retry"), (self.session, self.session), ("001", "001")),
            [True, False],
        )
        self.assertEqual(m.Balance.objects.get().physical, 5)
        self.assertEqual(m.Movement.objects.count(), 1)

    def test_competing_writes_with_same_revision_conflict(self):
        second_session = session_for(create_staff())
        self.assertCountEqual(
            self.race(
                ("first", "second"), (self.session, second_session), ("001", "002")
            ),
            [True, "conflict"],
        )
        self.assertEqual(m.Receipt.objects.count(), 1)

    def test_reconciliation_succeeds_inside_read_only_transaction(self):
        self.assertCountEqual(
            self.race(("retry", "retry"), (self.session, self.session), ("001", "001")),
            [True, False],
        )
        # A deliberate discrepancy in this disposable custodian-owned database.
        m.Balance.objects.update(physical=6)
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            discrepancies = services.reconciliation(self.location.pk)
        self.assertEqual(len(discrepancies), 1)
        self.assertEqual(discrepancies[0]["physical"], 6)
        self.assertEqual(discrepancies[0]["ledger_physical"], 5)
        self.assertEqual(m.Balance.objects.get().physical, 6)
        self.assertEqual(m.Movement.objects.count(), 1)

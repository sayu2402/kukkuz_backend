from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event

from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from apps.catalog.services import food_workflow
from apps.catalog.services.catalog import lock_catalog_writes
from apps.food_profiles.models import FoodProfileVersion
from apps.staff.tests.helpers import create_staff, session_for

from .. import models as m
from .. import services
from .reservation_fixtures import ReservationFixture


class ReservationConcurrencyTests(ReservationFixture, TransactionTestCase):
    def run_race(self, *commands):
        barrier = Barrier(len(commands))

        def run(callback):
            try:
                barrier.wait(timeout=10)
                callback()
                return "posted"
            except services.InventoryConflict:
                return "conflict"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(commands)) as pool:
            return list(pool.map(run, commands, timeout=20))

    def test_last_units_across_independent_staff_sessions(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        second = session_for(create_staff())
        self.assertCountEqual(
            self.run_race(
                lambda: self.reserve((sku, 5)),
                lambda: self.reserve((sku, 5), session=second),
            ),
            ["posted", "conflict"],
        )
        balance.refresh_from_db()
        self.assertEqual(balance.reserved, 5)
        self.assertEqual(m.Reservation.objects.count(), 1)

    def test_transfer_and_reservation_cannot_debit_same_units(self):
        sku, version = self.product()
        batch, balance = self.stock(sku, version)
        second = session_for(create_staff())
        destination = m.Location.objects.create(
            code="second-site", name="Synthetic destination", timezone="UTC"
        )
        self.assertCountEqual(
            self.run_race(
                lambda: self.reserve((sku, 5)),
                lambda: self.stock_action(
                    batch,
                    "transfer",
                    session=second,
                    receipt_id=balance.receipt_id,
                    destination_id=destination.pk,
                    expected_balance_revision=balance.revision,
                    quantity=5,
                ),
            ),
            ["posted", "conflict"],
        )
        self.assertEqual(services.reconciliation(self.location.pk), [])

    def test_consumption_and_cancellation_have_one_terminal_winner(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        op, _ = self.reserve((sku, 2))
        second = session_for(create_staff())
        self.assertCountEqual(
            self.run_race(
                lambda: self.action("consume", op.reservation),
                lambda: self.action("cancel", op.reservation, session=second),
            ),
            ["posted", "conflict"],
        )
        op.reservation.refresh_from_db()
        balance.refresh_from_db()
        self.assertEqual(balance.reserved, 0)
        self.assertEqual(
            balance.physical, 3 if op.reservation.state == "consumed" else 5
        )
        self.assertEqual(
            m.Operation.objects.filter(
                reservation=op.reservation, kind__in=["consume", "cancel"]
            ).count(),
            1,
        )

    def test_quarantine_and_consumption_serialize(self):
        sku, version = self.product()
        batch, balance = self.stock(sku, version)
        op, _ = self.reserve((sku, 2))
        second = session_for(create_staff())
        self.run_race(
            lambda: self.action("consume", op.reservation),
            lambda: self.stock_action(batch, "quarantine", session=second),
        )
        self.cleanup()
        op.reservation.refresh_from_db()
        balance.refresh_from_db()
        batch.refresh_from_db()
        self.assertIn(op.reservation.state, {"consumed", "invalidated"})
        if not batch.quarantined:
            # The quarantine observed the just-advanced batch revision and must be retried.
            self.stock_action(batch, "quarantine", session=second)
        self.assertEqual(
            balance.physical, 3 if op.reservation.state == "consumed" else 5
        )
        self.assertEqual(balance.reserved, 0)
        self.assertEqual(services.reconciliation(self.location.pk), [])

    def test_revocation_and_consumption_serialize(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        op, _ = self.reserve((sku, 2))
        second = session_for(create_staff())

        def revoke():
            sku.product.refresh_from_db()
            food_workflow.review(
                second,
                sku.product_id,
                version.pk,
                FoodProfileVersion.State.REVOKED,
                version.revision,
                sku.product.revision,
                reason="Synthetic safety withdrawal",
            )

        self.run_race(lambda: self.action("consume", op.reservation), revoke)
        self.cleanup()
        op.reservation.refresh_from_db()
        balance.refresh_from_db()
        version.refresh_from_db()
        self.assertEqual(version.state, FoodProfileVersion.State.REVOKED)
        self.assertIn(op.reservation.state, {"consumed", "invalidated"})
        self.assertEqual(
            balance.physical, 3 if op.reservation.state == "consumed" else 5
        )
        self.assertEqual(balance.reserved, 0)

    def test_lock_wait_crossing_expiry_blocks_consume_and_extension(self):
        sku, version = self.product()
        self.stock(sku, version)
        op, _ = self.reserve((sku, 2))
        res = op.reservation
        m.Reservation.objects.filter(pk=res.pk).update(
            expires_at=timezone.now() + timedelta(seconds=1)
        )
        attempting = Event()

        def consume():
            try:
                attempting.set()
                self.action("consume", res)
            except services.InventoryConflict:
                return "conflict"
            finally:
                connections.close_all()
            return "posted"

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic(), connection.cursor() as cursor:
                lock_catalog_writes()
                future = pool.submit(consume)
                self.assertTrue(attempting.wait(timeout=5))
                cursor.execute("SELECT pg_sleep(1.25)")
            self.assertEqual(future.result(timeout=10), "conflict")
        with self.assertRaises(services.InventoryConflict):
            self.action("extend", res)
        self.assertEqual(self.cleanup(), 1)
        res.refresh_from_db()
        self.assertEqual(res.state, "expired")

    def test_duplicate_cleanup_and_foreground_reclaim_race(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        op, _ = self.reserve((sku, 5))
        self.elapsed(op.reservation)
        self.assertEqual(
            self.run_race(
                self.cleanup,
                self.cleanup,
                lambda: self.reserve((sku, 5)),
            ).count("posted"),
            3,
        )
        balance.refresh_from_db()
        self.assertEqual(balance.reserved, 5)
        self.assertEqual(
            m.Operation.objects.filter(
                reservation=op.reservation, kind="expire"
            ).count(),
            1,
        )
        self.assertEqual(services.reconciliation(self.location.pk), [])

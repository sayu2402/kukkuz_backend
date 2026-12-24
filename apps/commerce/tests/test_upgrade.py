from uuid import uuid4

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from psycopg.types.json import Jsonb

from apps.inventory import models as inventory
from apps.inventory.services import eligible
from apps.inventory.tests.reservation_fixtures import ReservationFixture


class StageFourUpgradeTests(ReservationFixture, TransactionTestCase):
    def test_upgrade_preserves_reservations_restrictions_and_ledger(self):
        # Django gives this test its own disposable PostgreSQL database.
        executor = MigrationExecutor(connection)
        head = executor.loader.graph.leaf_nodes("commerce")[0]
        executor.migrate([("commerce", None)])
        try:
            sku, version = self.product()
            _, reserved_balance = self.stock(sku, version)
            reservation = self.reserve((sku, 2))[0].reservation
            restricted_sku, restricted_version = self.product("upgrade-recall-sku")
            lot, restricted_balance = self.stock(restricted_sku, restricted_version)
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT public.recall_command(%s,%s,%s,%s,%s,%s,%s,%s)",
                    [
                        self.owner.pk,
                        None,
                        "create",
                        0,
                        uuid4().hex,
                        "create",
                        "synthetic upgrade test",
                        Jsonb({"reference": "upgrade-test"}),
                    ],
                )
                event_id = cursor.fetchone()[0]
                cursor.execute(
                    "SELECT incident_id FROM recalls_event WHERE id = %s", [event_id]
                )
                incident_id = cursor.fetchone()[0]
                cursor.execute(
                    "SELECT public.recall_command(%s,%s,%s,%s,%s,%s,%s,%s)",
                    [
                        self.owner.pk,
                        incident_id,
                        "activate",
                        1,
                        uuid4().hex,
                        "activate",
                        "synthetic upgrade test",
                        Jsonb({"rules": [{"batch_id": str(lot.pk)}]}),
                    ],
                )
            self.assertFalse(eligible(restricted_balance))
            movements = list(inventory.Movement.objects.order_by("pk").values())
        finally:
            MigrationExecutor(connection).migrate([head])

        self.assertEqual(
            list(inventory.Movement.objects.order_by("pk").values()), movements
        )
        reserved_balance.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual(reserved_balance.reserved, 2)
        self.assertEqual(reservation.state, "active")
        self.assertFalse(eligible(restricted_balance))

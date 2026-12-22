from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from psycopg.types.json import Jsonb

from apps.inventory import models as inventory
from apps.inventory import services
from apps.inventory.tests.reservation_fixtures import POLICY, ReservationFixture
from apps.staff.tests.helpers import create_staff, session_for

from ..models import Event as RecallEvent


class RecallRaceTests(ReservationFixture, TransactionTestCase):
    def command(self, action, target, revision, data):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.recall_command(%s,%s,%s,%s,%s,%s,%s,%s)",
                [
                    self.owner.pk,
                    target,
                    action,
                    revision,
                    uuid4().hex,
                    "fixture",
                    "synthetic",
                    Jsonb(data),
                ],
            )
            return RecallEvent.objects.get(pk=cursor.fetchone()[0])

    def test_activation_wins_against_waiting_consumption_and_cleanup_releases_whole_reservation(
        self,
    ):
        first, first_version = self.product()
        second, second_version = self.product("other-recall-sku")
        lot, affected = self.stock(first, first_version)
        _, unaffected = self.stock(second, second_version)
        held = self.reserve((first, 3), (second, 2))[0].reservation
        incident = self.command(
            "create", None, 0, {"reference": "recall-race"}
        ).incident_id
        consumer = session_for(create_staff())
        attempting = Event()

        def consume():
            try:
                attempting.set()
                self.action("consume", held, session=consumer)
            except services.InventoryConflict:
                return "blocked"
            finally:
                connections.close_all()
            return "consumed"

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                self.command(
                    "activate", incident, 1, {"rules": [{"batch_id": str(lot.pk)}]}
                )
                future = pool.submit(consume)
                self.assertTrue(attempting.wait(5))
            self.assertEqual(future.result(10), "blocked")
        self.assertEqual(self.cleanup(), 1)
        self.assertEqual(self.cleanup(), 0)
        self.assertEqual(
            list(
                inventory.Balance.objects.filter(
                    pk__in=[affected.pk, unaffected.pk]
                ).values_list("reserved", flat=True)
            ),
            [0, 0],
        )
        self.assertEqual(services.reconciliation(self.location.pk), [])

    def test_activation_serializes_intake_transfer_and_quality_release(self):
        sku, version = self.product()
        lot, balance = self.stock(sku, version)
        held = self.stock_action(
            lot,
            "receive",
            quantity=2,
            source_document="synthetic",
            source_line=uuid4().hex,
        ).receipt
        held_balance = inventory.Balance.objects.get(receipt=held)
        destination = inventory.Location.objects.create(
            code="recall-race-destination",
            name="Synthetic",
            timezone="UTC",
            storage_policy_reference=POLICY,
        )
        incident = self.command(
            "create", None, 0, {"reference": "recall-movement-race"}
        ).incident_id
        sessions = [session_for(create_staff()) for _ in range(3)]
        for session in sessions:
            inventory.Reviewer.objects.create(
                staff=session.identity,
                synthetic=True,
                policy_reference=POLICY,
                qualification_reference="synthetic",
                valid_until=self.policy.valid_until,
            )

        def attempt(index):
            try:
                if index == 0:
                    return self.stock_action(
                        lot,
                        "receive",
                        session=sessions[index],
                        quantity=1,
                        source_document="synthetic",
                        source_line=uuid4().hex,
                    ).receipt_id
                if index == 1:
                    self.stock_action(
                        lot,
                        "transfer",
                        session=sessions[index],
                        receipt_id=balance.receipt_id,
                        destination_id=destination.pk,
                        quantity=1,
                        expected_balance_revision=balance.revision,
                    )
                else:
                    self.stock_action(
                        lot,
                        "release_hold",
                        session=sessions[index],
                        receipt_id=held.pk,
                        quantity=1,
                        expected_balance_revision=held_balance.revision,
                        evidence_reference="synthetic",
                        policy_reference=POLICY,
                    )
            except services.InventoryConflict:
                return "blocked"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=3) as pool:
            with transaction.atomic():
                self.command(
                    "activate", incident, 1, {"rules": [{"batch_id": str(lot.pk)}]}
                )
                futures = [pool.submit(attempt, n) for n in range(3)]
            receipt, transfer, release = [future.result(12) for future in futures]
        self.assertEqual((transfer, release), ("blocked", "blocked"))
        stock = inventory.Balance.objects.get(receipt_id=receipt)
        self.assertEqual((stock.physical, stock.held), (1, 1))
        self.assertFalse(services.eligible(stock))

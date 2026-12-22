from uuid import uuid4

from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.inventory import models as inventory
from apps.inventory import services
from apps.inventory.reservations import reservation_rows
from apps.inventory.tests.reservation_fixtures import POLICY, ReservationFixture
from apps.staff.models import StaffIdentity
from apps.staff.tests.helpers import create_staff, session_for

from ..models import Incident, Restriction

BASE = "/api/v1/staff/recalls/"


class RecallTests(ReservationFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient(enforce_csrf_checks=True)
        session_for(self.owner, self.client)
        self.csrf = self.client.get("/api/v1/staff/csrf/").json()["data"]["csrf_token"]

    def post(self, action="", incident=None, *, status=200, key=None, **data):
        path = BASE if incident is None else f"{BASE}{incident.pk}/{action}/"
        response = self.client.post(
            path,
            {
                "expected_revision": incident.revision if incident else 0,
                "reason": "Synthetic recall test",
                **data,
            },
            format="json",
            HTTP_X_CSRFTOKEN=self.csrf,
            HTTP_IDEMPOTENCY_KEY=key or uuid4().hex,
        )
        self.assertEqual(response.status_code, status, response.content)
        if incident:
            incident.refresh_from_db()
        return response.json()["data"]

    def incident(self):
        data = self.post(reference=uuid4().hex)
        return Incident.objects.get(pk=data["incident_id"])

    def test_targeted_lot_invalidation_and_later_receipt(self):
        sku, version = self.product()
        lot, balance = self.stock(sku, version)
        other, other_balance = self.stock(sku, version)
        reservation = self.reserve((sku, 1))[0].reservation
        incident = self.incident()
        self.post("activate", incident, rules=[{"batch_id": str(lot.pk)}])
        self.assertEqual(
            reservation_rows(self.owner).get(pk=reservation.pk).effective_state,
            "invalidated",
        )
        self.assertFalse(services.eligible(balance))
        self.assertTrue(services.eligible(other_balance))
        receipt = self.stock_action(
            lot,
            "receive",
            quantity=2,
            source_document="synthetic",
            source_line=uuid4().hex,
        ).receipt
        subsequent = inventory.Balance.objects.get(receipt=receipt)
        self.assertEqual((subsequent.physical, subsequent.held), (2, 2))
        self.assertFalse(services.eligible(subsequent))
        self.assertEqual(other_balance.receipt.batch_id, other.pk)

    def test_conjunctive_receipt_and_location_scope(self):
        sku, version = self.product()
        lot, balance = self.stock(sku, version)
        _, other = self.stock(sku, version, batch=lot)
        incident = self.incident()
        self.post(
            "activate",
            incident,
            rules=[
                {
                    "receipt_id": str(balance.receipt_id),
                    "location_id": str(self.location.pk),
                }
            ],
        )
        self.assertFalse(services.eligible(balance))
        self.assertTrue(services.eligible(other))
        manager = create_staff(StaffIdentity.Role.MANAGER)
        outsider = APIClient()
        session_for(manager, outsider)
        self.assertEqual(outsider.get(f"{BASE}{incident.pk}/impact/").status_code, 404)
        self.assertEqual(outsider.get(BASE).json()["data"]["count"], 0)

    def test_retirement_preserves_containment_and_overlapping_rule(self):
        sku, version = self.product()
        lot, balance = self.stock(sku, version)
        first, second = self.incident(), self.incident()
        for incident in (first, second):
            self.post("activate", incident, rules=[{"batch_id": str(lot.pk)}])
        scope = Restriction.objects.get(rule__incident=first)
        self.post("narrow", first, rule_id=str(scope.pk), evidence="synthetic")
        self.assertFalse(services.eligible(balance))
        self.post(
            "release",
            first,
            rule_id=str(scope.pk),
            balance_id=balance.pk,
            evidence="synthetic",
        )
        self.assertFalse(services.eligible(balance))
        self.assertEqual(balance.physical, 5)

    def test_close_requires_independent_review_and_keeps_stock_blocked(self):
        sku, version = self.product()
        lot, balance = self.stock(sku, version)
        incident = self.incident()
        self.post("activate", incident, rules=[{"batch_id": str(lot.pk)}])
        self.post("assess", incident)
        self.post("review", incident, status=403, evidence="synthetic")
        reviewer = create_staff()
        inventory.Reviewer.objects.create(
            staff=reviewer,
            synthetic=True,
            policy_reference=POLICY,
            qualification_reference="synthetic",
            valid_until=self.policy.valid_until,
        )
        session_for(reviewer, self.client)
        self.post("review", incident, evidence="synthetic")
        self.post("close", incident, status=403)
        session_for(self.owner, self.client)
        self.post("close", incident)
        self.assertFalse(services.eligible(balance))

    def test_scope_validation_and_replay(self):
        incident = self.incident()
        self.post("activate", incident, status=409, rules=[{}])
        self.post(
            "activate",
            incident,
            status=409,
            rules=[{"location_id": str(self.location.pk)}],
        )
        key = uuid4().hex
        data = self.post(key=key, reference="synthetic-replay")
        self.assertEqual(self.post(key=key, reference="synthetic-replay"), data)

    def test_disable_interface_retains_gate_and_restricted_notice_delivery(self):
        sku, version = self.product()
        lot, balance = self.stock(sku, version)
        incident = self.incident()
        self.post("activate", incident, rules=[{"batch_id": str(lot.pk)}])
        with override_settings(RECALL_INTERFACE_ENABLED=False):
            self.post("assess", incident, status=403)
            self.assertFalse(services.eligible(balance))
        role = "recall_notice_" + uuid4().hex[:12]
        with connection.cursor() as cursor:
            cursor.execute("CREATE ROLE " + role + " NOLOGIN")
            call_command("recall_grant_runtime", role, notices=True, verbosity=0)
            cursor.execute("SET LOCAL ROLE " + role)
            try:
                for query in (
                    "SELECT * FROM public.recalls_event",
                    "UPDATE public.inventory_balance SET physical=0",
                    "SELECT public.recall_command(NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL)",
                ):
                    with (
                        self.assertRaises(DatabaseError) as error,
                        transaction.atomic(),
                    ):
                        cursor.execute(query)
                    self.assertEqual(error.exception.__cause__.sqlstate, "42501")
                cursor.execute("SELECT public.recall_deliver_synthetic(25)")
                self.assertEqual(cursor.fetchone(), (2,))
                cursor.execute("SELECT public.recall_deliver_synthetic(25)")
                self.assertEqual(cursor.fetchone(), (0,))
            finally:
                cursor.execute("RESET ROLE")

    def test_controlled_transfer_posts_once_and_contains_destination(self):
        sku, version = self.product()
        lot, source = self.stock(sku, version)
        destination = inventory.Location.objects.create(
            code="recall-destination",
            name="Synthetic",
            timezone="UTC",
            storage_policy_reference=POLICY,
        )
        incident = self.incident()
        self.post(
            "activate",
            incident,
            rules=[{"batch_id": str(lot.pk), "location_id": str(self.location.pk)}],
        )
        source.refresh_from_db()
        with self.assertRaises(services.InventoryConflict):
            self.stock_action(
                lot,
                "transfer",
                receipt_id=source.receipt_id,
                destination_id=destination.pk,
                expected_balance_revision=source.revision,
                quantity=2,
            )
        rule = Restriction.objects.get(rule__incident=incident)
        other = self.incident()
        self.post(
            "activate",
            other,
            rules=[
                {
                    "receipt_id": str(source.receipt_id),
                    "location_id": str(self.location.pk),
                }
            ],
        )
        key = uuid4().hex
        args = dict(
            rule_id=str(rule.pk),
            balance_id=source.pk,
            destination_id=str(destination.pk),
            quantity=2,
            evidence="synthetic",
        )
        initial_revision = incident.revision
        event = self.post("controlled_transfer", incident, key=key, **args)
        incident.revision = initial_revision
        self.assertEqual(
            self.post("controlled_transfer", incident, key=key, **args), event
        )
        destination_balance = inventory.Balance.objects.get(
            receipt_id=source.receipt_id, location=destination
        )
        source.refresh_from_db()
        self.assertEqual(
            (source.physical, destination_balance.physical, destination_balance.held),
            (3, 2, 2),
        )
        self.assertFalse(services.eligible(destination_balance))
        self.assertEqual(destination_balance.impact_set.count(), 2)
        self.post("narrow", incident, rule_id=str(rule.pk), evidence="synthetic")
        self.post(
            "release",
            incident,
            rule_id=str(rule.pk),
            balance_id=destination_balance.pk,
            evidence="synthetic",
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.recall_blocked(%s,%s,%s)",
                [lot.pk, source.receipt_id, destination.pk],
            )
            self.assertEqual(cursor.fetchone(), (True,))
        self.assertEqual(services.reconciliation(destination.pk), [])

    def test_rejected_expansion_leaves_no_partial_restriction_or_notice(self):
        from ..models import Notice, Rule

        sku, version = self.product()
        first, _ = self.stock(sku, version)
        second, unaffected = self.stock(sku, version)
        incident = self.incident()
        self.post("activate", incident, rules=[{"batch_id": str(first.pk)}])
        count = Notice.objects.count()
        self.post(
            "expand", incident, status=409, rules=[{"batch_id": str(second.pk)}, {}]
        )
        self.assertEqual(Notice.objects.count(), count)
        self.assertEqual(Rule.objects.filter(incident=incident).count(), 1)
        self.assertTrue(services.eligible(unaffected))

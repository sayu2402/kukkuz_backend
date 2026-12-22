from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.catalog.models import Product, ProductVariant
from apps.catalog.tests.helpers import CatalogTestCase
from apps.staff.models import StaffIdentity
from apps.staff.tests.helpers import create_staff, session_for

from .. import models as m
from .. import services
from ..management.commands.inventory_grant_runtime import grant_inventory_runtime

BASE = "/api/v1/staff/inventory/"
POLICY = "Synthetic verification policy"


class InventoryTests(CatalogTestCase):
    def setUp(self):
        super().setUp()
        product, _, _ = self.draft_ready()
        self.publish(product)
        self.product_record = Product.objects.get(pk=product["id"])
        label = self.product_record.food_profile_version.labels.get()
        self.location = m.Location.objects.create(
            code="test-a",
            name="Synthetic A",
            timezone="UTC",
            storage_policy_reference=POLICY,
        )
        self.destination = m.Location.objects.create(
            code="test-b",
            name="Synthetic B",
            timezone="UTC",
            storage_policy_reference=POLICY,
        )
        self.batch = m.Batch.objects.create(
            variant=label.variant,
            label=label,
            source_key="synthetic-site",
            original_lot_code="0007",
            lot_key="0007",
            synthetic=True,
            marked_date=(timezone.now() + timedelta(days=1)).date().isoformat(),
            date_kind="expiry",
            date_policy_reference=POLICY,
            provenance_reference="Synthetic source only",
            expiry_at=timezone.now() + timedelta(days=1),
        )

    def apply(self, kind, *, key=None, status=None, **values):
        self.batch.refresh_from_db()
        common = dict(
            batch_id=self.batch.pk,
            location_id=self.location.pk,
            expected_revision=self.batch.revision,
            reason="Synthetic test operation",
        )
        result, created = services.execute(
            self.session, kind, key or uuid4().hex, common | values
        )
        if status is not None:
            self.assertEqual(created, status)
        return result

    def receive(self, line="001", quantity=12):
        return self.apply(
            "receive",
            quantity=quantity,
            source_document="synthetic-receipt",
            source_line=line,
        )

    def reviewer(self):
        m.Reviewer.objects.create(
            staff=self.owner,
            qualification_reference="Synthetic qualification",
            policy_reference=POLICY,
            valid_until=timezone.now() + timedelta(days=2),
            synthetic=True,
        )

    def release(self, receipt):
        self.apply(
            "release_batch",
            evidence_reference="Synthetic batch review",
            policy_reference=POLICY,
        )
        balance = m.Balance.objects.get(receipt=receipt)
        self.apply(
            "release_hold",
            receipt_id=receipt.pk,
            quantity=balance.held,
            expected_balance_revision=balance.revision,
            evidence_reference="Synthetic receipt review",
            policy_reference=POLICY,
        )
        return m.Balance.objects.get(pk=balance.pk)

    def test_lot_identity_leading_zeros_and_foreign_label(self):
        self.assertEqual(self.batch.original_lot_code, "0007")
        with self.assertRaises(IntegrityError), transaction.atomic():
            m.Batch.objects.create(
                variant=self.batch.variant,
                source_key=self.batch.source_key,
                original_lot_code="0007",
                lot_key="0007",
            )
        foreign = ProductVariant.objects.create(
            product=self.product_record,
            sku="SYNTH-FOREIGN-SKU",
            label="Synthetic SKU",
            net_weight_value=100,
            net_weight_unit="g",
            packaging_type="jar",
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            m.Batch.objects.create(
                variant=foreign,
                label=self.batch.label,
                source_key="synthetic-site",
                original_lot_code="008",
                lot_key="008",
                synthetic=True,
            )

    def test_receipt_releases_independent_of_later_receipt_and_expiry(self):
        first = self.receive()
        later = self.receive("002", 7)
        self.assertFalse(
            services.eligible(m.Balance.objects.get(receipt=first.receipt))
        )
        self.reviewer()
        balance = self.release(first.receipt)
        self.assertEqual((balance.physical, balance.held, balance.reserved), (12, 0, 0))
        self.assertTrue(services.eligible(balance))
        self.assertEqual(m.Balance.objects.get(receipt=later.receipt).held, 7)
        with patch.object(services, "timezone", wraps=timezone) as clock:
            clock.now.return_value = self.batch.expiry_at
            self.assertFalse(services.eligible(balance))
        self.apply("quarantine")
        self.assertFalse(services.eligible(m.Balance.objects.get(pk=balance.pk)))

    def test_owner_requires_qualified_review(self):
        self.receive()
        with self.assertRaises(services.InventoryConflict):
            self.apply(
                "release_batch",
                evidence_reference="Synthetic evidence",
                policy_reference=POLICY,
            )
        self.batch.refresh_from_db()
        self.assertTrue(self.batch.quarantined)
        self.assertFalse(m.Operation.objects.filter(kind="release_batch").exists())

    def test_transfer_conserves_and_holds_destination_stock(self):
        op = self.receive()
        self.reviewer()
        balance = self.release(op.receipt)
        transfer = self.apply(
            "transfer",
            receipt_id=op.receipt_id,
            destination_id=self.destination.pk,
            expected_balance_revision=balance.revision,
            quantity=5,
        )
        balance.refresh_from_db()
        other = m.Balance.objects.get(receipt=op.receipt, location=self.destination)
        self.assertEqual((balance.physical, other.physical, other.held), (7, 5, 5))
        self.assertEqual(
            sum(
                m.Movement.objects.filter(operation=transfer).values_list(
                    "physical_delta", flat=True
                )
            ),
            0,
        )
        self.assertEqual(services.reconciliation(self.location.pk), [])
        self.assertEqual(services.reconciliation(self.destination.pk), [])

    def test_overdraw_rolls_back_destination_and_operation(self):
        op = self.receive()
        self.reviewer()
        balance = self.release(op.receipt)
        before = m.Operation.objects.count()
        with self.assertRaises(services.InventoryConflict):
            self.apply(
                "transfer",
                receipt_id=op.receipt_id,
                destination_id=self.destination.pk,
                expected_balance_revision=balance.revision,
                quantity=99,
            )
        balance.refresh_from_db()
        self.assertEqual(balance.physical, 12)
        self.assertFalse(m.Balance.objects.filter(location=self.destination).exists())
        self.assertEqual(m.Operation.objects.count(), before)

    def test_adjustment_and_write_off_trace_receipt(self):
        op = self.receive()
        balance = m.Balance.objects.get(receipt=op.receipt)
        debit = self.apply(
            "write_off",
            receipt_id=op.receipt_id,
            expected_balance_revision=balance.revision,
            quantity=2,
            from_hold=True,
            correction_of_id=op.pk,
        )
        balance.refresh_from_db()
        self.assertEqual((balance.physical, balance.held), (10, 10))
        self.assertEqual(debit.correction_of_id, op.pk)
        added = self.apply(
            "adjust_in",
            quantity=3,
            source_document="synthetic-count",
            source_line="2",
            correction_of_id=op.pk,
        )
        self.assertEqual(m.Balance.objects.get(receipt=added.receipt).held, 3)

    def test_lost_response_replay_and_conflicting_key(self):
        values = dict(
            batch_id=self.batch.pk,
            location_id=self.location.pk,
            expected_revision=self.batch.revision,
            quantity=2,
            source_document="synthetic-doc",
            source_line="1",
            reason="Synthetic retry",
        )
        key = uuid4().hex
        first, _ = services.execute(self.session, "receive", key, values)
        repeated, created = services.execute(self.session, "receive", key, values)
        self.assertFalse(created)
        self.assertEqual(first.pk, repeated.pk)
        with self.assertRaises(services.InventoryConflict):
            services.execute(self.session, "receive", key, values | {"quantity": 3})
        self.assertEqual(m.Movement.objects.filter(operation=first).count(), 1)

    def test_staff_location_scope_and_csrf(self):
        receipt = self.receive().receipt
        client = APIClient(enforce_csrf_checks=True)
        operator = create_staff(StaffIdentity.Role.OPERATOR)
        session = session_for(operator, client)
        m.LocationGrant.objects.create(staff=operator, location=self.destination)
        from django.http import Http404

        for revision in (1, 2):
            with self.subTest(revision=revision), self.assertRaises(Http404):
                services.execute(
                    session,
                    "receive",
                    f"out-of-scope-{revision}",
                    dict(
                        batch_id=receipt.batch_id,
                        location_id=self.destination.pk,
                        expected_revision=revision,
                        quantity=1,
                        source_document="Synthetic receipt",
                        source_line=str(revision),
                        reason="Out-of-scope intake",
                    ),
                )
        self.assertEqual(client.get(BASE + f"receipts/{receipt.pk}/").status_code, 404)
        self.assertEqual(
            client.get(BASE + f"receipts/?location_id={self.location.pk}").status_code,
            404,
        )
        self.assertEqual(client.get(BASE + "receipts/").json()["data"]["count"], 0)
        self.assertEqual(
            client.post(BASE + "receipts/post/", {}, format="json").status_code, 403
        )
        self.assertEqual(client.get(BASE + "audit/").status_code, 403)
        self.assertEqual(
            client.get(reverse("staff-inventory:locations")).status_code, 200
        )

    def test_transfer_requires_access_to_both_locations(self):
        receipt = self.receive().receipt
        manager = create_staff(StaffIdentity.Role.MANAGER)
        sess = session_for(manager)
        m.LocationGrant.objects.create(staff=manager, location=self.location)
        from django.http import Http404

        with self.assertRaises(Http404):
            services.execute(
                sess,
                "transfer",
                "scoped-transfer",
                dict(
                    batch_id=self.batch.pk,
                    location_id=self.location.pk,
                    destination_id=self.destination.pk,
                    receipt_id=receipt.pk,
                    quantity=1,
                    expected_revision=2,
                    expected_balance_revision=1,
                    reason="Synthetic transfer",
                ),
            )

    def test_ledger_updates_rejection_and_reserved_zero(self):
        self.receive()
        with self.assertRaises(IntegrityError), transaction.atomic():
            m.Movement.objects.update(physical_delta=0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            m.Balance.objects.update(reserved=1)
        m.Balance.objects.update(physical=15)
        self.assertEqual(len(services.reconciliation(self.location.pk)), 1)
        self.assertEqual(m.Balance.objects.get().physical, 15)

    def test_runtime_role_guards_projection_ledger_and_reviewer_grants(self):
        receipt = self.receive().receipt
        operation = m.Operation.objects.create(
            kind="write_off",
            actor=self.owner,
            batch=self.batch,
            location=self.location,
            receipt=receipt,
            quantity=1,
            from_hold=True,
            reason="Synthetic runtime posting",
            key="runtime-role-test",
            request_hash="synthetic",
        )
        role = "inventory_test_" + uuid4().hex[:12]
        with connection.cursor() as cursor:
            cursor.execute("CREATE ROLE " + role + " NOLOGIN")
            cursor.execute(
                "SELECT has_function_privilege(%s, 'public.inventory_apply_posting(uuid)', 'EXECUTE')",
                [role],
            )
            self.assertEqual(cursor.fetchone(), (False,))
            grant_inventory_runtime(cursor, role)
            cursor.execute("SET LOCAL ROLE " + role)
            try:
                for query in (
                    "UPDATE inventory_balance SET physical = 9",
                    "DELETE FROM inventory_movement",
                    "TRUNCATE inventory_movement",
                    "UPDATE inventory_batch SET quarantined = false",
                    "UPDATE inventory_reviewer SET valid_until = now()",
                    "SELECT qualification_reference FROM inventory_reviewer",
                ):
                    with (
                        self.subTest(query=query),
                        self.assertRaises(DatabaseError),
                        transaction.atomic(),
                    ):
                        cursor.execute(query)
                cursor.execute("SELECT count(*) FROM inventory_movement")
                self.assertEqual(cursor.fetchone()[0], 1)
                cursor.execute(
                    "SELECT public.inventory_apply_posting(%s)", [operation.pk]
                )
                cursor.execute("SELECT physical, held, reserved FROM inventory_balance")
                self.assertEqual(cursor.fetchone(), (11, 11, 0))
                cursor.execute(
                    "SELECT revision FROM inventory_batch WHERE id = %s",
                    [self.batch.pk],
                )
                self.assertEqual(cursor.fetchone(), (3,))
            finally:
                cursor.execute("RESET ROLE")

    def test_posting_uses_fixed_database_search_paths(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT prosecdef, proconfig FROM pg_proc
                WHERE oid = 'public.inventory_apply_posting(uuid)'::regprocedure
                """)
            self.assertEqual(
                cursor.fetchone(), (True, ["search_path=pg_catalog, pg_temp"])
            )
            cursor.execute("""
                SELECT proname, prosecdef, proconfig
                FROM pg_proc WHERE oid IN (
                    'public.inventory_operation_requires_posting()'::regprocedure,
                    'public.inventory_receipt_requires_posting()'::regprocedure
                )
                """)
            self.assertCountEqual(
                cursor.fetchall(),
                [
                    (name, False, ["search_path=pg_catalog, public, pg_temp"])
                    for name in (
                        "inventory_operation_requires_posting",
                        "inventory_receipt_requires_posting",
                    )
                ],
            )

    def test_staff_receipt_endpoint_replays_prior_operation(self):
        csrf = self.client.get("/api/v1/staff/csrf/").json()["data"]["csrf_token"]
        body = dict(
            batch_id=str(self.batch.pk),
            location_id=str(self.location.pk),
            expected_revision=self.batch.revision,
            quantity=2,
            source_document="synthetic-http",
            source_line="001",
            reason="Synthetic receipt",
        )
        headers = {
            "HTTP_X_CSRFTOKEN": csrf,
            "HTTP_IDEMPOTENCY_KEY": "inventory-http-test",
        }
        first = self.client.post(
            BASE + "receipts/post/", body, format="json", **headers
        )
        result = self.envelope(first, 201)["data"]
        repeated = self.client.post(
            BASE + "receipts/post/", body, format="json", **headers
        )
        self.assertEqual(self.envelope(repeated, 200)["data"], result)
        changed = self.client.post(
            BASE + "receipts/post/", body | {"quantity": 5}, format="json", **headers
        )
        self.envelope(changed, 409)
        self.assertEqual(m.Balance.objects.get().physical, 2)

    def test_production_catalog_mode_cannot_release_synthetic(self):
        receipt = self.receive().receipt
        self.reviewer()
        self.release(receipt)
        with self.settings(
            CATALOG_SYNTHETIC_PUBLICATION=False, INVENTORY_COMMERCIAL_RELEASE=True
        ):
            self.assertFalse(services.eligible(m.Balance.objects.get(receipt=receipt)))

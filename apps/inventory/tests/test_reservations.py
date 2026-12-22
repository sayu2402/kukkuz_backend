from datetime import timedelta
from uuid import uuid4

from django.core.management.base import CommandError
from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from apps.catalog.services.publication import Action, transition
from apps.staff.models import StaffIdentity
from apps.staff.tests.helpers import create_staff, session_for

from .. import models as m
from .. import services
from ..management.commands.inventory_grant_runtime import grant_inventory_runtime
from ..reservations import reservation_rows
from .reservation_fixtures import BASE, ReservationFixture


class ReservationTests(ReservationFixture, TestCase):
    def test_split_fefo_and_first_receipt_tie_breaker(self):
        sku, version = self.product()
        now = timezone.now()
        tied_cutoff = now + timedelta(hours=2)
        _, later = self.stock(sku, version, units=2)
        first_batch, first = self.stock(sku, version, units=2, cutoff=tied_cutoff)
        _, second = self.stock(sku, version, units=2, cutoff=tied_cutoff)
        _, repeat = self.stock(sku, version, units=2, batch=first_batch)
        op, _ = self.reserve((sku, 5))
        self.assertEqual(
            list(
                m.Allocation.objects.filter(line__reservation=op.reservation)
                .order_by("rank")
                .values_list("balance_id", "quantity")
            ),
            [(first.pk, 2), (repeat.pk, 2), (second.pk, 1)],
        )
        later.refresh_from_db()
        self.assertEqual(later.reserved, 0)
        self.assertEqual(services.reconciliation(self.location.pk), [])

    def test_multi_sku_shortage_rolls_back_allocations_and_audit(self):
        first, first_version = self.product()
        second, second_version = self.product("second-reservation-sku")
        sku_pairs = sorted(
            ((first, first_version), (second, second_version)),
            key=lambda row: row[0].pk,
        )
        _, first_balance = self.stock(*sku_pairs[0], units=5)
        self.stock(*sku_pairs[1], units=1)
        counts = tuple(
            model.objects.count() for model in (m.Operation, m.Movement, m.Posted)
        )
        with self.assertRaises(services.InventoryConflict):
            self.reserve((sku_pairs[0][0], 4), (sku_pairs[1][0], 2))
        first_balance.refresh_from_db()
        self.assertEqual(first_balance.reserved, 0)
        self.assertFalse(m.Reservation.objects.exists())
        self.assertFalse(m.Allocation.objects.exists())
        self.assertEqual(
            tuple(
                model.objects.count() for model in (m.Operation, m.Movement, m.Posted)
            ),
            counts,
        )

    def test_replay_and_consume_exact_stock(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        first, created = self.reserve((sku, 3), key="same")
        same, duplicate = self.reserve((sku, 3), key="same")
        self.assertTrue(created)
        self.assertFalse(duplicate)
        self.assertEqual(first.pk, same.pk)
        with self.assertRaises(services.InventoryConflict):
            self.reserve((sku, 4), key="same")
        self.action("consume", first.reservation)
        first.reservation.refresh_from_db()
        balance.refresh_from_db()
        self.assertEqual((balance.physical, balance.held, balance.reserved), (2, 0, 0))
        self.assertEqual(first.reservation.state, m.Reservation.State.CONSUMED)
        with self.assertRaises(services.InventoryConflict):
            self.action("consume", first.reservation)
        self.assertEqual(services.reconciliation(self.location.pk), [])

    def test_expired_reservation_reclaims_all_skus_and_cleanup_is_idempotent(self):
        sku, version = self.product()
        other, other_version = self.product("other-reservation-sku")
        _, balance = self.stock(sku, version)
        _, other_balance = self.stock(other, other_version)
        op, _ = self.reserve((sku, 5), (other, 4))
        self.elapsed(op.reservation)
        self.assertEqual(
            reservation_rows(self.owner).get(pk=op.reservation_id).effective_state,
            "expired",
        )
        with self.assertRaises(services.InventoryConflict):
            self.action("extend", op.reservation)
        self.reserve((sku, 5))
        self.assertEqual(self.cleanup(), 0)
        other_balance.refresh_from_db()
        balance.refresh_from_db()
        op.reservation.refresh_from_db()
        self.assertEqual(
            (balance.reserved, other_balance.reserved, op.reservation.state),
            (5, 0, "expired"),
        )
        self.assertEqual(
            m.Operation.objects.filter(
                reservation=op.reservation, kind="expire"
            ).count(),
            1,
        )

    def test_one_extension_and_disable_and_drain_preserves_history(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        op, _ = self.reserve((sku, 2))
        before = op.reservation.expires_at
        self.action("extend", op.reservation)
        op.reservation.refresh_from_db()
        self.assertGreater(op.reservation.expires_at, before)
        self.assertLessEqual(op.reservation.expires_at, op.reservation.hard_expires_at)
        with self.assertRaises(services.InventoryConflict):
            self.action("extend", op.reservation)
        self.policy.allow_reserve = False
        self.policy.save(update_fields=["allow_reserve"])
        with override_settings(INVENTORY_RESERVATIONS_ENABLED=False):
            with self.assertRaises(PermissionDenied):
                self.reserve((sku, 1))
            self.assertEqual(self.cleanup(), 1)
        op.reservation.refresh_from_db()
        balance.refresh_from_db()
        self.assertEqual((op.reservation.state, balance.reserved), ("invalidated", 0))
        self.assertTrue(
            m.Allocation.objects.filter(line__reservation=op.reservation).exists()
        )
        self.assertEqual(services.reconciliation(self.location.pk), [])

    def test_withdraw_and_republish_does_not_revive_reservation(self):
        sku, version = self.product()
        self.stock(sku, version)
        op, _ = self.reserve((sku, 5))
        product = sku.product
        product.refresh_from_db()
        product = transition(
            self.session,
            product.pk,
            Action.WITHDRAW,
            product.revision,
            reason="Synthetic stop",
        )
        for action in (Action.SUBMIT, Action.PUBLISH):
            product = transition(
                self.session,
                product.pk,
                action,
                product.revision,
                food_profile_version_id=version.pk,
            )
        self.assertEqual(
            reservation_rows(self.owner).get(pk=op.reservation_id).effective_state,
            "invalidated",
        )
        with self.assertRaises(services.InventoryConflict):
            self.action("consume", op.reservation)
        self.reserve((sku, 5))
        self.assertEqual(self.cleanup(), 0)

    def test_urgent_hold_releases_entire_multi_sku_reservation(self):
        sku, version = self.product()
        other, other_version = self.product("hold-reservation-sku")
        batch, first = self.stock(sku, version)
        _, second = self.stock(other, other_version)
        op, _ = self.reserve((sku, 5), (other, 5))
        first.refresh_from_db()
        self.stock_action(
            batch,
            "hold",
            receipt_id=first.receipt_id,
            quantity=5,
            expected_balance_revision=first.revision,
        )
        first.refresh_from_db()
        second.refresh_from_db()
        op.reservation.refresh_from_db()
        self.assertEqual(
            (first.held, first.reserved, second.reserved, op.reservation.state),
            (5, 0, 0, "invalidated"),
        )
        self.assertEqual(services.reconciliation(self.location.pk), [])

    def test_quantity_policy_limits_and_expiry_horizon(self):
        sku, version = self.product()
        self.stock(sku, version, cutoff=timezone.now() + timedelta(seconds=30))
        with self.assertRaises(services.InventoryConflict):
            self.reserve((sku, 1))
        self.stock(sku, version, units=12)
        self.policy.max_units = 2
        self.policy.save()
        with self.assertRaises(services.InventoryConflict):
            self.reserve((sku, 3))
        self.assertFalse(m.Reservation.objects.exists())

    def test_staff_api_scopes_csrf_and_consumption_permission(self):
        sku, version = self.product()
        self.stock(sku, version)
        client = APIClient(enforce_csrf_checks=True)
        self.assertEqual(client.get(BASE).status_code, 403)
        session_for(self.owner, client)
        body = dict(
            location_id=str(self.location.pk),
            reason="Synthetic test",
            lines=[dict(variant_id=str(sku.pk), quantity=1)],
        )
        self.assertEqual(client.post(BASE, body, format="json").status_code, 403)
        headers = dict(
            HTTP_X_CSRFTOKEN=client.get("/api/v1/staff/csrf/").json()["data"][
                "csrf_token"
            ],
            HTTP_IDEMPOTENCY_KEY="api-reservation",
        )
        response = client.post(BASE, body, format="json", **headers)
        self.assertEqual(response.status_code, 201, response.content)
        reservation = response.json()["data"]["reservation_id"]
        self.assertEqual(
            client.post(BASE, body, format="json", **headers).status_code, 200
        )
        detail = client.get(f"{BASE}{reservation}/").json()["data"]
        self.assertEqual(detail["effective_state"], "active")
        self.assertNotIn("guest_binding", detail)
        self.assertNotIn("customer_id", detail)
        manager = create_staff(StaffIdentity.Role.MANAGER)
        other_session = session_for(manager, client)
        self.assertEqual(client.get(f"{BASE}{reservation}/").status_code, 404)
        with self.assertRaises(Http404):
            self.reserve((sku, 1), session=other_session)
        m.LocationGrant.objects.create(staff=manager, location=self.location)
        self.assertEqual(client.get(f"{BASE}{reservation}/").status_code, 200)
        with self.assertRaises(PermissionDenied):
            self.action(
                "consume",
                m.Reservation.objects.get(pk=reservation),
                session=other_session,
            )

    def test_worker_execution_permissions_and_runtime_write_denials(self):
        sku, version = self.product()
        self.stock(sku, version)
        op, _ = self.reserve((sku, 2))
        valid, _ = self.reserve((sku, 1))
        self.elapsed(op.reservation)
        api, worker = (
            "reservation_api_" + uuid4().hex[:10],
            "reservation_worker_" + uuid4().hex[:10],
        )
        with connection.cursor() as cursor:
            for role, cleanup in ((api, False), (worker, True)):
                cursor.execute("CREATE ROLE " + role + " NOLOGIN")
                grant_inventory_runtime(cursor, role, cleanup=cleanup)
                cursor.execute("SET LOCAL ROLE " + role)
                try:
                    for statement in (
                        "UPDATE inventory_reservation SET state = 'consumed'",
                        "DELETE FROM inventory_allocation",
                        "UPDATE inventory_balance SET reserved = 0",
                        "UPDATE inventory_movement SET reserved_after = 0",
                        "UPDATE inventory_batch SET quarantined = false",
                        "DELETE FROM inventory_eligibilitystop",
                        "SELECT public.inventory_reservation_lock()",
                    ):
                        with (
                            self.subTest(role=role, statement=statement),
                            self.assertRaises(DatabaseError) as denied,
                            transaction.atomic(),
                        ):
                            cursor.execute(statement)
                        self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
                    if cleanup:
                        cursor.execute(
                            "SELECT public.inventory_cleanup_reservations(25, 1000)"
                        )
                        self.assertEqual(cursor.fetchone(), (1,))
                        with (
                            self.assertRaises(DatabaseError) as denied,
                            transaction.atomic(),
                        ):
                            cursor.execute(
                                "SELECT public.inventory_reservation_command(NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 1)"
                            )
                        self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
                    else:
                        with self.assertRaises(DatabaseError), transaction.atomic():
                            cursor.execute(
                                "SELECT public.inventory_cleanup_reservations(25, 1000)"
                            )
                finally:
                    cursor.execute("RESET ROLE")
        self.assertEqual(self.cleanup(), 0)
        self.assertEqual(
            reservation_rows(self.owner).get(pk=valid.reservation_id).effective_state,
            "active",
        )
        self.assertFalse(
            m.Operation.objects.filter(
                reservation=valid.reservation, actor__isnull=True
            ).exists()
        )

    def test_api_role_provisioning_requires_independent_role_authority(self):
        role = "reservation_api_" + uuid4().hex[:10]
        group = "reservation_group_" + uuid4().hex[:10]
        with connection.cursor() as cursor:
            for name in (role, group):
                cursor.execute("CREATE ROLE " + name + " NOLOGIN")
            cursor.execute(f"GRANT {group} TO {role} WITH INHERIT FALSE, SET TRUE")
            with self.assertRaisesMessage(
                CommandError, "ability to assume another role"
            ):
                grant_inventory_runtime(cursor, role)

    def test_worker_provisioning_rejects_existing_catalog_table_access(self):
        role = "reservation_worker_" + uuid4().hex[:10]
        with connection.cursor() as cursor:
            cursor.execute("CREATE ROLE " + role + " NOLOGIN")
            cursor.execute("GRANT SELECT ON public.catalog_product TO " + role)
            with self.assertRaisesMessage(
                CommandError, "permissions beyond reservation finalization"
            ):
                grant_inventory_runtime(cursor, role, cleanup=True)

    def test_postgres_replay_is_bound_to_the_original_reservation(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        first, _ = self.reserve((sku, 1))
        second, _ = self.reserve((sku, 1))
        cancelled, _ = self.action("cancel", first.reservation)
        with (
            self.assertRaises(DatabaseError) as conflict,
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "SELECT * FROM public.inventory_reservation_command("
                "%s, 'cancel', %s, %s, %s, NULL, %s, %s, NULL, 1000)",
                [
                    self.owner.pk,
                    cancelled.key,
                    cancelled.request_hash,
                    cancelled.reason,
                    second.reservation_id,
                    second.reservation.revision,
                ],
            )
        self.assertEqual(conflict.exception.__cause__.sqlstate, "23514")
        second.reservation.refresh_from_db()
        balance.refresh_from_db()
        self.assertEqual((second.reservation.state, balance.reserved), ("active", 1))

    def test_consumption_requires_environment_and_location_policy(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        self.policy.allow_consume = False
        self.policy.save(update_fields=["allow_consume"])
        op, _ = self.reserve((sku, 2))
        with self.assertRaises(PermissionDenied):
            self.action("consume", op.reservation)
        with override_settings(
            INVENTORY_RESERVATIONS_ENABLED=False, INVENTORY_CONSUMPTION_ENABLED=False
        ):
            with self.assertRaises(PermissionDenied):
                self.reserve((sku, 1))
            with self.assertRaises(PermissionDenied):
                self.action("consume", op.reservation)
        balance.refresh_from_db()
        self.assertEqual((balance.physical, balance.reserved), (5, 2))

    def test_interrupted_cleanup_rolls_back_stock_state_and_audit(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        op, _ = self.reserve((sku, 2))
        self.elapsed(op.reservation)
        with transaction.atomic():
            self.assertEqual(self.cleanup(), 1)
            transaction.set_rollback(True)
        balance.refresh_from_db()
        op.reservation.refresh_from_db()
        self.assertEqual((balance.reserved, op.reservation.state), (2, "active"))
        self.assertFalse(
            m.Operation.objects.filter(
                reservation=op.reservation, kind="expire"
            ).exists()
        )
        self.assertEqual(self.cleanup(), 1)
        self.assertEqual(self.cleanup(), 0)

    def test_transfer_of_free_units_preserves_reserved_ledger_snapshot(self):
        sku, version = self.product()
        batch, balance = self.stock(sku, version)
        self.reserve((sku, 2))
        balance.refresh_from_db()
        destination = m.Location.objects.create(
            code="free-transfer",
            name="Synthetic destination",
            timezone="UTC",
        )
        transfer = self.stock_action(
            batch,
            "transfer",
            receipt_id=balance.receipt_id,
            quantity=3,
            expected_balance_revision=balance.revision,
            destination_id=destination.pk,
        )
        self.assertEqual(
            m.Movement.objects.get(operation=transfer, balance=balance).reserved_after,
            2,
        )
        self.assertEqual(services.reconciliation(self.location.pk), [])
        self.assertEqual(services.reconciliation(destination.pk), [])

    def test_due_unrelated_reservation_releases_site_capacity(self):
        sku, version = self.product()
        other, other_version = self.product("site-capacity-sku")
        self.stock(sku, version)
        self.stock(other, other_version)
        self.policy.max_active = 1
        self.policy.save(update_fields=["max_active"])
        first, _ = self.reserve((sku, 1))
        with self.assertRaises(services.InventoryConflict):
            self.reserve((other, 1))
        self.elapsed(first.reservation)
        second, _ = self.reserve((other, 1))
        self.assertNotEqual(first.reservation_id, second.reservation_id)
        first.reservation.refresh_from_db()
        self.assertEqual(first.reservation.state, "expired")

    def test_reconciliation_detects_reserved_projection_drift(self):
        sku, version = self.product()
        _, balance = self.stock(sku, version)
        self.reserve((sku, 2))
        m.Balance.objects.filter(pk=balance.pk).update(reserved=3)
        (row,) = services.reconciliation(self.location.pk)
        self.assertEqual(
            (row["reserved"], row["ledger_reserved"], row["allocated_reserved"]),
            (3, 2, 2),
        )
        balance.refresh_from_db()
        self.assertEqual(balance.reserved, 3)

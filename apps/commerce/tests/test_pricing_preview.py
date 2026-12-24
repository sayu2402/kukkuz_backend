from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from django.db import connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.inventory import models as inventory
from apps.inventory.tests.reservation_fixtures import ReservationFixture
from apps.staff.tests.helpers import create_staff, session_for

from ..models import Event as CommerceEvent
from ..pricing_models import Offer, OfferApproval, OfferSchedule, OfferVersion
from ..services import pricing
from ..services.commands import CommerceConflict, execute


class PricingPreviewTests(ReservationFixture, TransactionTestCase):
    def market_command(self, resource, action, record=None, **values):
        return execute(
            self.session,
            resource,
            action,
            record["id"] if record else None,
            uuid4().hex,
            {
                "reason": "Synthetic preview",
                "expected_revision": record["revision"] if record else 0,
                **values,
            },
        )

    def stage_five_a(self):
        sku, food = self.product()
        market = self.market_command(
            "markets", "create", code="in", country="IN", currency="INR"
        )
        market = self.market_command(
            "markets",
            "approve",
            market,
            valid_until=timezone.now() + timedelta(hours=1),
            evidence_reference="synthetic",
            rules=[{"pin": "100001", "allowed": True}],
        )
        market = self.market_command("markets", "activate", market)
        listing = self.market_command(
            "listings", "create", market_id=market["id"], variant_id=sku.id
        )
        listing = self.market_command(
            "listings",
            "approve",
            listing,
            label_id=food.labels.get(variant=sku).id,
            valid_until=timezone.now() + timedelta(minutes=10),
            evidence_reference="synthetic",
        )
        listing = self.market_command("listings", "activate", listing)
        return market, listing, sku, food

    def offer(self, kind, action, record=None, session=None, **values):
        return pricing.offer_command(
            session or self.session,
            kind,
            action,
            record["id"] if record else None,
            uuid4().hex,
            {
                "reason": "Synthetic preview",
                "expected_revision": record["revision"] if record else 0,
                **values,
            },
        )

    def approve(self, kind, record):
        version = record["version_id"]
        record = self.offer(kind, "submit", record, version_id=version)
        return self.offer(
            kind, "approve", record, version_id=version, evidence_reference="synthetic"
        )

    def terms(self):
        return {
            "starts_at": timezone.now() - timedelta(seconds=1),
            "ends_at": timezone.now() + timedelta(minutes=5),
        }

    def price(self, listing):
        draft = self.offer(
            "price",
            "create",
            listing_id=listing["id"],
            currency="INR",
            amount_minor="105",
            **self.terms(),
        )
        return self.approve("price", draft)

    def test_coherent_preview_during_promotion_publication(self):
        market, listing, sku, _ = self.stage_five_a()
        amount = self.price(listing)
        self.offer("price", "publish", amount, version_id=amount["version_id"])
        offer = self.offer(
            "promotion",
            "create",
            market_id=market["id"],
            currency="INR",
            basis_points=1000,
            scopes=[
                {"kind": "category", "id": self.category.id},
                {"kind": "sku", "id": sku.id},
            ],
            **self.terms(),
        )
        offer = self.approve("promotion", offer)
        ready = Event()
        published = Event()
        worker = session_for(create_staff())
        evaluate_at = timezone.now() + timedelta(minutes=2)
        original = pricing.current_listings

        def finish_publication():
            try:
                if not ready.wait(10):
                    raise AssertionError("Preview did not reach the snapshot boundary.")
                self.offer(
                    "promotion",
                    "publish",
                    offer,
                    session=worker,
                    version_id=offer["version_id"],
                )
            finally:
                published.set()
                connections.close_all()

        def pause():
            ready.set()
            self.assertTrue(published.wait(10))
            return original()

        with ThreadPoolExecutor(max_workers=1) as pool:
            worker_result = pool.submit(finish_publication)
            with patch.object(pricing, "current_listings", side_effect=pause):
                before = pricing.preview(
                    self.session,
                    market["id"],
                    [{"sku_id": sku.id, "quantity": 1}],
                    evaluate_at=evaluate_at,
                )
            worker_result.result(10)
        self.assertEqual(before["discount_minor"], "0")
        after = pricing.preview(
            self.session,
            market["id"],
            [{"sku_id": sku.id, "quantity": 1}],
            evaluate_at=evaluate_at,
        )
        self.assertEqual(after["discount_minor"], "11")
        self.assertEqual(after["net_minor"], "94")
        self.assertEqual(len(after["promotion"]["matches"][sku.id]), 2)
        self.market_command("markets", "suspend", market)
        with self.assertRaises(CommerceConflict):
            pricing.preview(
                self.session, market["id"], [{"sku_id": sku.id, "quantity": 1}]
            )

    def test_concurrent_price_publication_has_one_winner(self):
        _, listing, _, _ = self.stage_five_a()
        first = self.price(listing)
        second = self.offer(
            "price", "version", first, amount_minor="300", **self.terms()
        )
        second = self.approve("price", second)
        version_one = first["version_id"]
        first = {**second, "version_id": version_one}
        other = session_for(create_staff())
        attempting = Event()

        def publish():
            try:
                attempting.set()
                return self.offer(
                    "price",
                    "publish",
                    second,
                    session=other,
                    version_id=second["version_id"],
                )
            except CommerceConflict:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                self.offer("price", "publish", first, version_id=first["version_id"])
                parallel = pool.submit(publish)
                self.assertTrue(attempting.wait(5))
            self.assertIsNone(parallel.result(10))
        self.assertEqual(OfferSchedule.objects.count(), 1)

    def test_populated_upgrade_and_operational_rollback_preserve_history(self):
        executor = MigrationExecutor(pricing.connection)
        head = executor.loader.graph.leaf_nodes("commerce")[0]
        executor.migrate([("commerce", "0003_restricted_commands")])
        try:
            market, listing, sku, food = self.stage_five_a()
            _, balance = self.stock(sku, food)
            reservation = self.reserve((sku, 2))[0].reservation
            balances = list(inventory.Balance.objects.values())
            ledger = list(inventory.Movement.objects.values())
            events = list(CommerceEvent.objects.values())
        finally:
            MigrationExecutor(pricing.connection).migrate([head])
        self.assertEqual(list(inventory.Balance.objects.values()), balances)
        self.assertEqual(list(inventory.Movement.objects.values()), ledger)
        self.assertEqual(list(CommerceEvent.objects.values()), events)
        self.assertEqual(inventory.Balance.objects.get(pk=balance.pk).reserved, 2)
        reservation.refresh_from_db()
        self.assertEqual(reservation.state, "active")
        version = self.price(listing)
        self.offer("price", "publish", version, version_id=version["version_id"])
        promotion = self.offer(
            "promotion",
            "create",
            market_id=market["id"],
            currency="INR",
            amount_minor="5",
            whole_market=True,
            **self.terms(),
        )
        promotion = self.approve("promotion", promotion)
        self.offer(
            "promotion", "publish", promotion, version_id=promotion["version_id"]
        )
        models = (Offer, OfferVersion, OfferApproval, OfferSchedule, CommerceEvent)
        before = [list(model.objects.order_by("pk").values()) for model in models]
        with override_settings(CATALOG_SYNTHETIC_PUBLICATION=False):
            self.assertRaises(
                pricing.PermissionDenied,
                pricing.preview,
                self.session,
                market["id"],
                [{"sku_id": sku.id, "quantity": 1}],
            )
        self.assertEqual(
            [list(model.objects.order_by("pk").values()) for model in models], before
        )

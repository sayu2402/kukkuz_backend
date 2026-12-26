from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import DatabaseError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.http import Http404
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from psycopg import sql
from psycopg.types.json import Jsonb
from rest_framework.test import APIClient

from apps.accounts.services.identity import SESSION_GENERATION_KEY
from apps.accounts.tests.helpers import PASSWORD, AccountsTestCase
from apps.inventory import models as stock
from apps.inventory.tests.reservation_fixtures import ReservationFixture

from ..models import Market
from ..quote_models import FulfilmentCoverage, QuoteSnapshot
from ..services import quotes
from . import test_pricing_preview

BASE = "/api/v1/markets/in/"


@override_settings(COMMERCE_QUOTES_ENABLED=True)
class MerchandiseQuotesTests(ReservationFixture, TransactionTestCase):
    market_command = test_pricing_preview.PricingPreviewTests.market_command
    stage_five_a = test_pricing_preview.PricingPreviewTests.stage_five_a
    offer = test_pricing_preview.PricingPreviewTests.offer
    approve = test_pricing_preview.PricingPreviewTests.approve
    terms = test_pricing_preview.PricingPreviewTests.terms
    price = test_pricing_preview.PricingPreviewTests.price

    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(COMMERCE_RATE_PREFIX=f"test:quotes:{uuid4().hex}")
        )

    def prepare(self, *, units=5, cutoff=None):
        market, listing, sku, food = self.stage_five_a()
        price = self.price(listing)
        self.offer("price", "publish", price, version_id=price["version_id"])
        coverage = FulfilmentCoverage.objects.create(
            market_policy_id=Market.objects.get(pk=market["id"]).policy_id,
            location=self.location,
            approved_until=timezone.now() + timedelta(minutes=8),
            enabled=True,
        )
        batch, balance = self.stock(sku, food, units=units, cutoff=cutoff)
        return market, sku, food, coverage, batch, balance

    def request(self, client, path, payload=None, *, key="sample", csrf=True):
        headers = {"HTTP_IDEMPOTENCY_KEY": key}
        if csrf:
            headers["HTTP_X_CSRFTOKEN"] = client.get("/api/v1/auth/csrf/").json()[
                "data"
            ]["csrf_token"]
        return client.post(path, payload or {}, format="json", **headers)

    def guest(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertEqual(
            self.request(client, "/api/v1/commerce/session/").status_code, 200
        )
        return client

    def test_guest_issue_replay_and_cross_guest_isolation(self):
        _, sku, _, _, _, balance = self.prepare()
        client = APIClient(enforce_csrf_checks=True)
        self.assertEqual(
            self.request(client, "/api/v1/commerce/session/", csrf=False).status_code,
            403,
        )
        payload = {
            "pin": " 100001 ",
            "lines": [{"sku_id": str(sku.id), "quantity": 1}] * 2,
        }
        self.assertEqual(
            self.request(client, BASE + "quotes/", payload).status_code, 403
        )
        self.assertEqual(
            self.request(client, "/api/v1/commerce/session/").status_code, 200
        )
        before = stock.Movement.objects.count()
        created = self.request(client, BASE + "quotes/", payload)
        self.assertEqual(created.status_code, 201, created.content)
        quote = created.json()["data"]
        self.assertEqual(quote["net_minor"], "210")
        self.assertEqual(len(quote["lines"]), 1)
        self.assertNotIn("location", str(quote))
        self.assertNotIn("100001", str(quote))
        self.assertIn("no-store", created.headers["Cache-Control"])
        payload["lines"] = [{"sku_id": str(sku.id), "quantity": 2}]
        replay = self.request(client, BASE + "quotes/", payload)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(replay.json()["data"], quote)
        payload["lines"][0]["quantity"] = 3
        self.assertEqual(
            self.request(client, BASE + "quotes/", payload).status_code, 409
        )
        path = BASE + f"quotes/{quote['id']}/revalidate/"
        self.assertEqual(self.request(client, path).status_code, 200)
        stranger = self.guest()
        outside = self.request(stranger, path)
        missing = self.request(stranger, BASE + f"quotes/{uuid4()}/revalidate/")
        self.assertEqual(outside.status_code, 404)
        self.assertEqual(outside.json(), missing.json())
        self.assertEqual(stock.Movement.objects.count(), before)
        balance.refresh_from_db()
        self.assertEqual(balance.reserved, 0)

    def test_guest_customer_equivalence_and_login_logout_isolation(self):
        _, sku, _, _, _, _ = self.prepare()
        client = self.guest()
        payload = {"pin": "100001", "lines": [{"sku_id": str(sku.id), "quantity": 1}]}
        guest_quote = self.request(client, BASE + "quotes/", payload).json()["data"]
        old_session = client.cookies["sessionid"].value
        customer = AccountsTestCase.customer(self)
        signin = self.request(
            client,
            "/api/v1/auth/login/",
            {"email": customer.email, "password": PASSWORD},
        )
        self.assertEqual(signin.status_code, 204, signin.content)
        self.assertNotEqual(client.cookies["sessionid"].value, old_session)
        guest_path = BASE + f"quotes/{guest_quote['id']}/revalidate/"
        self.assertEqual(self.request(client, guest_path).status_code, 404)
        owned = self.request(client, BASE + "quotes/", payload)
        self.assertEqual(owned.status_code, 201, owned.content)
        account_quote = owned.json()["data"]
        self.assertEqual(account_quote["lines"], guest_quote["lines"])
        self.assertEqual(account_quote["net_minor"], guest_quote["net_minor"])
        account_path = BASE + f"quotes/{account_quote['id']}/revalidate/"
        other = APIClient(enforce_csrf_checks=True)
        other_user = AccountsTestCase.customer(self, "different@example.invalid")
        other.force_login(other_user)
        session = other.session
        session[SESSION_GENERATION_KEY] = other_user.session_generation
        session.save()
        self.assertEqual(self.request(other, account_path).status_code, 404)
        self.assertEqual(self.request(client, "/api/v1/auth/logout/").status_code, 204)
        self.assertEqual(self.request(client, account_path).status_code, 404)
        self.assertEqual(self.request(client, guest_path).status_code, 404)

    def test_no_warehouse_fallback_and_persisted_reservation_capacity(self):
        _, sku, food, coverage, _, _ = self.prepare(units=3)
        first = self.location
        self.location = stock.Location.objects.create(
            code="secondary-synthetic",
            name="Synthetic location",
            timezone="UTC",
            storage_policy_reference=first.storage_policy_reference,
        )
        self.stock(sku, food, units=5)
        self.location = first
        self.reserve((sku, 2))
        with connection.cursor() as cursor:
            # Advance the read timestamp while leaving the real reservation pending cleanup.
            cursor.execute("SELECT id,expires_at FROM inventory_reservation LIMIT 1")
            _, expiry = cursor.fetchone()
        from apps.inventory.availability import quote_availability

        self.assertIsNone(quote_availability(coverage.location_id, {sku.id: 2}, expiry))
        with self.assertRaises(quotes.QuoteConflict):
            quotes.assess("in", "100001", {sku.id: 2})
        with self.assertRaises(quotes.QuoteConflict):
            quotes.assess("in", "100002", {sku.id: 1})
        coverage.enabled = False
        coverage.save(update_fields=["enabled"])
        with self.assertRaises(Http404):
            quotes.assess("in", "100001", {sku.id: 1})

    def test_future_promotion_caps_quote_and_terms_revalidate(self):
        market, sku, _, _, _, _ = self.prepare()
        start = timezone.now() + timedelta(minutes=1)
        draft = self.offer(
            "promotion",
            "create",
            market_id=market["id"],
            currency="INR",
            whole_market=True,
            basis_points=1000,
            starts_at=start,
            ends_at=start + timedelta(minutes=1),
        )
        approved = self.approve("promotion", draft)
        self.offer("promotion", "publish", approved, version_id=approved["version_id"])
        quote, _ = quotes.issue("a" * 64, "promo-start", "in", "100001", {sku.id: 1})
        self.assertEqual(quote.expires_at, start)
        with self.assertRaises(quotes.QuoteConflict) as expired:
            quotes.revalidate_current("a" * 64, "in", quote.pk, start)
        self.assertEqual(expired.exception.get_codes(), "quote_expired")
        self.market_command("markets", "suspend", market)
        with self.assertRaises(quotes.QuoteConflict) as stale:
            quotes.revalidate("a" * 64, "in", quote.pk)
        self.assertEqual(stale.exception.get_codes(), "quote_stale")

    def test_concurrent_issue_returns_one_snapshot(self):
        _, sku, _, _, _, _ = self.prepare()

        def attempt():
            try:
                record, created = quotes.issue(
                    "b" * 64, "duplicate", "in", "100001", {sku.id: 1}
                )
                return record.pk, created
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        self.assertEqual({row[0] for row in results}, {QuoteSnapshot.objects.get().id})
        self.assertEqual(sorted(row[1] for row in results), [False, True])

    def test_ip_budget_survives_guest_cookie_churn_and_redis_failure(self):
        with override_settings(COMMERCE_IP_BURST=1):
            self.guest()
            second = APIClient(enforce_csrf_checks=True)
            response = self.request(second, "/api/v1/commerce/session/")
            self.assertEqual(response.status_code, 429)
            self.assertIn("Retry-After", response)
        from redis.exceptions import ConnectionError

        with patch(
            "apps.commerce.services.quote_access.Redis.from_url",
            side_effect=ConnectionError,
        ):
            response = self.request(
                APIClient(enforce_csrf_checks=True), BASE + "quotes/"
            )
        self.assertEqual(response.status_code, 503)
        self.assertFalse(QuoteSnapshot.objects.exists())

    def test_read_only_role_and_bounded_retention(self):
        _, sku, _, coverage, _, _ = self.prepare()
        with override_settings(COMMERCE_QUOTE_SECONDS=1, COMMERCE_RETENTION_SECONDS=1):
            quote, _ = quotes.issue("c" * 64, "short", "in", "100001", {sku.id: 1})
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(1.05)")
        with transaction.atomic(), connection.cursor() as cursor:
            runtime = "quote_" + uuid4().hex[:12]
            cleanup = "cleanup_" + uuid4().hex[:12]
            for role in (runtime, cleanup):
                cursor.execute(
                    sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role))
                )
            call_command("commerce_grant_quotes", runtime)
            call_command("commerce_grant_quotes", cleanup, cleanup=True)
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(runtime)))
            cursor.execute(
                "SELECT public.inventory_quote_availability(%s,clock_timestamp(),%s::jsonb)",
                [coverage.location_id, f'[{{"sku_id":"{sku.id}","quantity":1}}]'],
            )
            self.assertIsNotNone(cursor.fetchone()[0])
            for table in (
                "inventory_balance",
                "inventory_reservation",
                "inventory_allocation",
                "inventory_movement",
                "recalls_restriction",
                "commerce_quotesnapshot",
            ):
                with self.assertRaises(DatabaseError) as denied, transaction.atomic():
                    cursor.execute(
                        sql.SQL("DELETE FROM {}").format(sql.Identifier(table))
                    )
                self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            cursor.execute("RESET ROLE")
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(cleanup)))
            for expected in (1, 0):
                cursor.execute("SELECT public.commerce_purge_quotes()")
                self.assertEqual(cursor.fetchone()[0], expected)
            cursor.execute("RESET ROLE")
        self.assertFalse(QuoteSnapshot.objects.filter(pk=quote.pk).exists())

    def test_populated_stage_five_b_upgrade_retains_inventory_and_terms(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes("commerce")[0]
        executor.migrate([("commerce", "0005_offer_commands")])
        try:
            market, listing, sku, food = self.stage_five_a()
            self.stock(sku, food)
            reservation = self.reserve((sku, 2))[0].reservation
            price = self.price(listing)
            self.offer("price", "publish", price, version_id=price["version_id"])
            before = list(stock.Balance.objects.order_by("pk").values())
            ledger = list(stock.Movement.objects.order_by("pk").values())
        finally:
            MigrationExecutor(connection).migrate([latest])
        self.assertEqual(list(stock.Balance.objects.order_by("pk").values()), before)
        self.assertEqual(list(stock.Movement.objects.order_by("pk").values()), ledger)
        reservation.refresh_from_db()
        self.assertEqual(reservation.state, "active")
        self.assertTrue(Market.objects.filter(pk=market["id"]).exists())

    def test_recall_immediately_invalidates_existing_quote(self):
        _, sku, _, _, batch, _ = self.prepare()
        snapshot, _ = quotes.issue(
            "d" * 64, "before-recall", "in", "100001", {sku.id: 1}
        )
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.recall_command(%s,%s,%s,%s,%s,%s,%s,%s)",
                [
                    self.owner.pk,
                    None,
                    "create",
                    0,
                    uuid4().hex,
                    "synthetic",
                    "synthetic",
                    Jsonb({"reference": "quote-test-recall"}),
                ],
            )
            event_id = cursor.fetchone()[0]
            cursor.execute(
                "SELECT incident_id FROM recalls_event WHERE id=%s", [event_id]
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
                    "synthetic",
                    "synthetic",
                    Jsonb({"rules": [{"batch_id": str(batch.id)}]}),
                ],
            )
        before = list(stock.Movement.objects.order_by("pk").values())
        with self.assertRaises(quotes.QuoteConflict) as denied:
            quotes.revalidate("d" * 64, "in", snapshot.pk)
        self.assertEqual(denied.exception.get_codes(), "quote_stale")
        self.assertEqual(list(stock.Movement.objects.order_by("pk").values()), before)
        self.assertTrue(QuoteSnapshot.objects.filter(pk=snapshot.pk).exists())

    def test_launch_slot_constraint_and_closed_replay(self):
        _, sku, _, coverage, _, _ = self.prepare()
        quote, _ = quotes.issue("e" * 64, "closed-replay", "in", "100001", {sku.id: 1})
        with self.assertRaises(DatabaseError), transaction.atomic():
            FulfilmentCoverage.objects.create(
                id=2,
                market_policy=coverage.market_policy,
                location=coverage.location,
                approved_until=coverage.approved_until,
            )
        with override_settings(CATALOG_SYNTHETIC_PUBLICATION=False):
            with self.assertRaises(Http404):
                quotes.issue("e" * 64, "closed-replay", "in", "100001", {sku.id: 1})
        self.assertTrue(QuoteSnapshot.objects.filter(pk=quote.pk).exists())

    def test_raw_body_scope_and_duplicate_quantity_limits(self):
        client = self.guest()
        csrf = client.get("/api/v1/auth/csrf/").json()["data"]["csrf_token"]
        outside = client.post(
            BASE + "eligibility/",
            '{"pin":"' + "0" * 65536 + '"}',
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(outside.status_code, 400)
        sku = str(uuid4())
        body = {"pin": "100001", "lines": [{"sku_id": sku, "quantity": 501}] * 2}
        self.assertEqual(
            self.request(client, BASE + "eligibility/", body).status_code, 400
        )
        body["warehouse_id"] = str(uuid4())
        self.assertEqual(
            self.request(client, BASE + "eligibility/", body).status_code, 400
        )
        self.assertFalse(QuoteSnapshot.objects.exists())

    def test_restricted_runtime_issues_and_cannot_mutate_quote_history(self):
        _, sku, _, _, _, _ = self.prepare()
        role = "quote_issue_" + uuid4().hex[:12]
        principal = sql.Identifier(role)
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(principal))
        try:
            call_command("commerce_grant_quotes", role)
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL(
                        "GRANT SELECT ON commerce_market, commerce_marketpolicy, "
                        "commerce_destinationrule, commerce_listing, commerce_listingapproval, "
                        "commerce_offer, commerce_offerapproval, commerce_offerversion, "
                        "commerce_offerschedule, commerce_promotionscope, catalog_product, "
                        "catalog_productvariant, catalog_category, catalog_productcategory, "
                        "catalog_productmedia, food_profiles_foodprofileversion, "
                        "food_profiles_variantlabel TO {}"
                    ).format(principal)
                )
                cursor.execute(sql.SQL("SET ROLE {}").format(principal))
            try:
                record, created = quotes.issue(
                    "f" * 64, "role-issuance", "in", "100001", {sku.id: 2}
                )
                self.assertTrue(created)
                self.assertEqual(record.lines.get().net_minor, 210)
                with connection.cursor() as cursor:
                    for statement in (
                        "UPDATE commerce_quotesnapshot SET owner=owner",
                        "UPDATE commerce_quoteline SET quantity=quantity",
                        "DELETE FROM commerce_quoteline",
                        "UPDATE inventory_balance SET physical=physical",
                        "SELECT public.commerce_purge_quotes()",
                    ):
                        with (
                            self.assertRaises(DatabaseError) as denied,
                            transaction.atomic(),
                        ):
                            cursor.execute(statement)
                        self.assertEqual(denied.exception.__cause__.sqlstate, "42501")
            finally:
                with connection.cursor() as cursor:
                    cursor.execute("RESET ROLE")
        finally:
            with connection.cursor() as cursor:
                cursor.execute(sql.SQL("DROP OWNED BY {}").format(principal))
                cursor.execute(sql.SQL("DROP ROLE {}").format(principal))

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Value
from django.utils import timezone
from psycopg import sql
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from apps.catalog.tests.helpers import CatalogTestCase
from apps.food_profiles.models import VariantLabel
from apps.staff.models import StaffIdentity
from apps.staff.tests.helpers import create_staff, session_for

from ..models import Event, Market, MarketPolicy
from ..services.commands import execute
from ..services.eligibility import eligible

BASE = "/api/v1/staff/commerce/"


class CommerceTests(CatalogTestCase):
    def command(self, path, payload, status=200, *, key=None, csrf=True, client=None):
        client = self.client if client is None else client
        headers = {"HTTP_IDEMPOTENCY_KEY": key or str(uuid4())}
        if csrf:
            headers["HTTP_X_CSRFTOKEN"] = client.get("/api/v1/staff/csrf/").json()[
                "data"
            ]["csrf_token"]
        body = {"reason": "Synthetic acceptance test", **payload}
        return self.envelope(
            client.post(BASE + path, body, format="json", **headers), status
        )["data"]

    def market(self, country="IN", currency="INR"):
        return self.command(
            "markets/",
            {
                "code": country.lower(),
                "country": country,
                "currency": currency,
                "expected_revision": 0,
            },
        )

    def change_market(self, market, action, status=200, **values):
        return self.command(
            f"markets/{market['id']}/{action}/",
            {"expected_revision": market["revision"], **values},
            status,
        )

    def policy(self, market, status=200, **changes):
        return self.change_market(
            market,
            "approve",
            status,
            evidence_reference="synthetic record",
            valid_until=(timezone.now() + timedelta(hours=2)).isoformat(),
            rules=changes.get(
                "rules",
                [
                    {"pin": " 100001 ", "allowed": True},
                    {"pin": "100003", "allowed": False},
                ],
            ),
        )

    def test_market_revision_replay_and_approval_history(self):
        market = self.market()
        self.change_market(market, "activate", 409)
        approved = self.policy(market)
        self.change_market(market, "activate", 409)
        key = str(uuid4())
        path = f"markets/{market['id']}/activate/"
        values = {"expected_revision": approved["revision"]}
        active = self.command(path, values, key=key)
        self.assertEqual(self.command(path, values, key=key), active)
        self.command(path, {**values, "reason": "Changed"}, 409, key=key)
        self.assertEqual(Event.objects.count(), 3)
        self.change_market(active, "suspend")
        with self.assertRaises(IntegrityError), transaction.atomic():
            MarketPolicy.objects.filter(pk=approved["approval_id"]).update(
                evidence_reference="changed"
            )

    def test_ambiguous_pins_and_international_market_fail_closed(self):
        market = self.market()
        self.policy(
            market,
            400,
            rules=[
                {"pin": "100001", "allowed": True},
                {"pin": " 100001 ", "allowed": False},
            ],
        )
        self.policy(market, 400, rules=[{"pin": "０００００１", "allowed": True}])
        self.policy(self.market("US", "USD"), 409)

    def test_staff_manager_and_missing_csrf_are_denied(self):
        client = APIClient(enforce_csrf_checks=True)
        session_for(create_staff(role=StaffIdentity.Role.MANAGER), client)
        self.command("markets/", {}, 403, client=client)
        self.command("markets/", {}, 403, csrf=False)
        self.assertFalse(Event.objects.exists())

    def active_listing(self, market=None, slug="synthetic-product"):
        if market is None:
            market = self.change_market(self.policy(self.market()), "activate")
        product, variant, _ = self.draft_ready(slug, self.category(f"category-{slug}"))
        self.publish(product)
        label = VariantLabel.objects.get(variant_id=variant["id"])
        listing = self.command(
            "listings/",
            {
                "market_id": market["id"],
                "variant_id": variant["id"],
                "expected_revision": 0,
            },
        )
        path = f"listings/{listing['id']}/"
        approval = self.command(
            path + "approve/",
            {
                "expected_revision": listing["revision"],
                "label_id": label.pk,
                "valid_until": (timezone.now() + timedelta(minutes=10)).isoformat(),
                "evidence_reference": "synthetic listing evidence",
            },
        )
        self.command(path + "activate/", {"expected_revision": approval["revision"]})
        return market, product, variant, label

    def test_listing_and_destination_eligibility_invalidated_by_suspension(self):
        market, _, variant, _ = self.active_listing()
        self.assertTrue(eligible(market["id"], variant["id"], " 100001 "))
        self.assertFalse(eligible(market["id"], variant["id"], "100002"))
        self.assertFalse(eligible(market["id"], variant["id"], "100003"))
        with patch(
            "apps.commerce.services.eligibility.Now",
            return_value=Value(timezone.now() + timedelta(hours=3)),
        ):
            self.assertFalse(eligible(market["id"], variant["id"], "100001"))
        self.change_market(market, "suspend")
        self.assertFalse(eligible(market["id"], variant["id"], "100001"))

    def test_food_revocation_and_catalog_withdrawal_invalidate_market_eligibility(self):
        market = self.change_market(self.policy(self.market()), "activate")
        for action in ("revoke", "withdraw"):
            with self.subTest(action=action):
                market, product, variant, label = self.active_listing(market, action)
                self.assertTrue(eligible(market["id"], variant["id"], "100001"))
                if action == "revoke":
                    version = label.version
                    self.write(
                        f"products/{product['id']}/food-profiles/versions/{version.pk}/revoke/",
                        {
                            "expected_revision": version.revision,
                            "expected_catalog_revision": self.revision(product)[
                                "expected_revision"
                            ],
                            "reason": "Synthetic revocation",
                        },
                        200,
                    )
                else:
                    self.write(
                        f"products/{product['id']}/withdraw/",
                        {**self.revision(product), "reason": "Synthetic withdrawal"},
                        200,
                    )
                self.assertFalse(eligible(market["id"], variant["id"], "100001"))

    def test_missing_and_expired_market_approval_evidence(self):
        market = self.market()
        rules = [{"pin": "100001", "allowed": True}]
        self.change_market(
            market,
            "approve",
            400,
            valid_until=(timezone.now() + timedelta(hours=1)).isoformat(),
            rules=rules,
        )
        self.change_market(
            market,
            "approve",
            409,
            evidence_reference="expired synthetic evidence",
            valid_until=(timezone.now() - timedelta(seconds=1)).isoformat(),
            rules=rules,
        )
        self.change_market(market, "activate", 409)
        self.assertFalse(MarketPolicy.objects.exists())

    def test_write_rollback_if_audit_fails(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE FUNCTION public.test_commerce_audit_failure() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'synthetic audit failure'; END; $$;
                CREATE TRIGGER test_commerce_audit_failure BEFORE INSERT ON commerce_event
                FOR EACH ROW EXECUTE FUNCTION public.test_commerce_audit_failure();
                """)
        with self.assertRaises(DatabaseError):
            execute(
                self.session,
                "markets",
                "create",
                None,
                uuid4().hex,
                {
                    "code": "india",
                    "country": "IN",
                    "currency": "INR",
                    "reason": "synthetic",
                    "expected_revision": 0,
                },
            )
        self.assertFalse(Market.objects.exists())

    def test_restricted_role_executes_command_without_table_or_session_access(self):
        role_name = "commerce_commands_" + uuid4().hex[:12]
        role = sql.Identifier(role_name)
        manager = session_for(create_staff(role=StaffIdentity.Role.MANAGER))
        values = {
            "code": "india",
            "country": "IN",
            "currency": "INR",
            "reason": "restricted synthetic command",
            "expected_revision": 0,
        }
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
            call_command("commerce_grant_synthetic", role_name)
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            try:
                market = execute(
                    self.session, "markets", "create", None, "create-market", values
                )
                self.assertEqual(
                    execute(
                        self.session, "markets", "create", None, "create-market", values
                    ),
                    market,
                )
                with self.assertRaises(PermissionDenied):
                    execute(
                        manager, "markets", "create", None, "manager-create", values
                    )
                for query in (
                    "SELECT digest FROM staff_staffsession",
                    "UPDATE commerce_market SET state='active'",
                    "INSERT INTO commerce_marketpolicy (market_id) VALUES (NULL)",
                    "DELETE FROM commerce_event",
                    "SELECT public.commerce_current_label(NULL,NULL,NULL)",
                ):
                    with (
                        self.assertRaises(DatabaseError) as caught,
                        transaction.atomic(),
                    ):
                        cursor.execute(query)
                    self.assertEqual(caught.exception.__cause__.sqlstate, "42501")
            finally:
                cursor.execute("RESET ROLE")
        self.assertEqual(Market.objects.get().revision, 1)
        self.assertEqual(Event.objects.count(), 1)

    def test_read_only_database_role_cannot_mutate_commerce(self):
        self.market()
        role = sql.Identifier("commerce_reader_" + uuid4().hex[:12])
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(role))
            cursor.execute(
                sql.SQL("GRANT SELECT ON commerce_market TO {}").format(role)
            )
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(role))
            try:
                cursor.execute("SELECT count(*) FROM commerce_market")
                self.assertEqual(cursor.fetchone(), (1,))
                for query in (
                    "UPDATE commerce_market SET state='active'",
                    "DELETE FROM commerce_marketpolicy",
                    "DELETE FROM commerce_event",
                ):
                    with (
                        self.assertRaises(DatabaseError) as caught,
                        transaction.atomic(),
                    ):
                        cursor.execute(query)
                    self.assertEqual(caught.exception.__cause__.sqlstate, "42501")
            finally:
                cursor.execute("RESET ROLE")

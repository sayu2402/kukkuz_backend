from datetime import timedelta
from uuid import uuid4

from django.core.management import call_command
from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from psycopg import sql

from apps.catalog.tests.helpers import CatalogTestCase

from ..models import Event, Listing
from ..pricing_models import Offer, OfferSchedule, OfferVersion
from ..services.pricing import offer_command
from . import test_commands


class PriceWorkflowTests(CatalogTestCase):
    command = test_commands.CommerceTests.command
    market = test_commands.CommerceTests.market
    policy = test_commands.CommerceTests.policy
    change_market = test_commands.CommerceTests.change_market
    active_listing = test_commands.CommerceTests.active_listing

    def prepare_price(self):
        market, _, sku, _ = self.active_listing()
        listing = Listing.objects.get(market_id=market["id"], variant_id=sku["id"])
        self.now = timezone.now()
        self.terms = {
            "amount_minor": "10000",
            "starts_at": (self.now + timedelta(minutes=1)).isoformat(),
            "ends_at": (self.now + timedelta(minutes=5)).isoformat(),
        }
        return market, listing

    def review_version(self, record):
        for action in ("submit", "approve"):
            values = {"expected_revision": record["revision"]}
            if action == "approve":
                values["evidence_reference"] = "synthetic review"
            record = self.command(
                f"prices/{record['id']}/versions/{record['version_id']}/{action}/",
                values,
            )
        return record

    def create_price(self, listing):
        return self.command(
            "prices/",
            {
                **self.terms,
                "listing_id": str(listing.id),
                "currency": "INR",
                "expected_revision": 0,
            },
        )

    def test_scheduled_price_supersession_and_revision(self):
        _, listing = self.prepare_price()
        first = self.review_version(self.create_price(listing))
        path = f"prices/{first['id']}/"
        published = self.command(
            path + f"versions/{first['version_id']}/publish/",
            {"expected_revision": first["revision"]},
        )
        initial = OfferSchedule.objects.get()
        self.assertEqual(initial.period.lower, self.now + timedelta(minutes=1))
        cutover = self.now + timedelta(minutes=3)
        values = {
            "expected_revision": published["revision"],
            **self.terms,
            "starts_at": cutover.isoformat(),
        }
        second = self.review_version(self.command(path + "versions/", values))
        self.command(
            path + f"versions/{second['version_id']}/publish/",
            {"expected_revision": second["revision"]},
            409,
        )
        self.command(
            path + "supersede/",
            {
                "expected_revision": second["revision"],
                "version_id": second["version_id"],
                "cutover": (self.now - timedelta(seconds=1)).isoformat(),
            },
            409,
        )
        result = self.command(
            path + "supersede/",
            {
                "expected_revision": second["revision"],
                "version_id": second["version_id"],
                "cutover": cutover.isoformat(),
            },
        )
        initial.refresh_from_db()
        self.assertEqual(initial.period.upper, cutover)
        self.assertEqual(
            OfferSchedule.objects.exclude(pk=initial.pk).get().period.lower, cutover
        )
        self.assertEqual(result["revision"], second["revision"] + 1)
        with self.assertRaises(DatabaseError), transaction.atomic():
            OfferVersion.objects.filter(pk=first["version_id"]).update(amount_minor=2)

    def test_currency_and_stale_listing_fail_closed(self):
        market, listing = self.prepare_price()
        self.command(
            "prices/",
            {
                **self.terms,
                "listing_id": str(listing.pk),
                "currency": "USD",
                "expected_revision": 0,
            },
            400,
        )
        draft = self.review_version(self.create_price(listing))
        self.change_market(market, "suspend")
        self.command(
            f"prices/{draft['id']}/versions/{draft['version_id']}/publish/",
            {"expected_revision": draft["revision"]},
            409,
        )
        self.assertFalse(OfferSchedule.objects.exists())

    def test_granted_runtime_command_and_direct_write_denial(self):
        market, _ = self.prepare_price()
        role = "pricing_runtime_" + uuid4().hex[:12]
        values = {
            "expected_revision": 0,
            "reason": "Synthetic promotion",
            "market_id": market["id"],
            "currency": "INR",
            "basis_points": 1000,
            "whole_market": True,
            "starts_at": self.terms["starts_at"],
            "ends_at": self.terms["ends_at"],
        }
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role))
            )
            call_command("commerce_grant_synthetic", role)
            cursor.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            try:
                result = offer_command(
                    self.session, "promotion", "create", None, "synthetic", values
                )
                self.assertEqual(
                    offer_command(
                        self.session, "promotion", "create", None, "synthetic", values
                    ),
                    result,
                )
                for table in (
                    "offer",
                    "offerversion",
                    "offerapproval",
                    "offerschedule",
                    "event",
                ):
                    with (
                        self.assertRaises(DatabaseError) as error,
                        transaction.atomic(),
                    ):
                        cursor.execute(
                            sql.SQL("DELETE FROM {}").format(
                                sql.Identifier("commerce_" + table)
                            )
                        )
                    self.assertEqual(error.exception.__cause__.sqlstate, "42501")
            finally:
                cursor.execute("RESET ROLE")
        self.assertEqual(Offer.objects.filter(kind="promotion").count(), 1)
        self.assertEqual(Event.objects.filter(action="promotion.create").count(), 1)

    def test_audit_failure_rolls_back_approval_publication(self):
        _, listing = self.prepare_price()
        approved = self.review_version(self.create_price(listing))
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE FUNCTION public.test_price_audit_failure() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'synthetic audit failure'; END; $$;
                CREATE TRIGGER test_price_audit_failure BEFORE INSERT ON commerce_event
                FOR EACH ROW EXECUTE FUNCTION public.test_price_audit_failure();
                """)
        with self.assertRaises(DatabaseError):
            offer_command(
                self.session,
                "price",
                "publish",
                approved["id"],
                uuid4().hex,
                {
                    "version_id": approved["version_id"],
                    "expected_revision": approved["revision"],
                    "reason": "synthetic",
                },
            )
        self.assertFalse(OfferSchedule.objects.exists())
        self.assertFalse(Event.objects.filter(action="price.publish").exists())
        self.assertEqual(
            Offer.objects.get(pk=approved["id"]).revision, approved["revision"]
        )

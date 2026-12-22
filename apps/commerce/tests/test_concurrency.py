from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from uuid import uuid4

from django.db import connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.staff.tests.helpers import create_staff, session_for

from ..models import Market
from ..services.commands import CommerceConflict, execute


@override_settings(CATALOG_SYNTHETIC_PUBLICATION=True)
class MarketRaceTests(TransactionTestCase):
    def test_revocation_serializes_with_concurrent_activation(self):
        owner = session_for(create_staff())
        other_owner = session_for(create_staff())
        market = execute(
            owner,
            "markets",
            "create",
            None,
            uuid4().hex,
            {
                "country": "IN",
                "currency": "INR",
                "code": "india",
                "expected_revision": 0,
                "reason": "synthetic",
            },
        )
        execute(
            owner,
            "markets",
            "approve",
            market["id"],
            uuid4().hex,
            {
                "expected_revision": 1,
                "reason": "synthetic",
                "valid_until": timezone.now() + timedelta(hours=1),
                "evidence_reference": "synthetic reference",
                "rules": [{"pin": "100001", "allowed": True}],
            },
        )
        attempting = Event()

        def activate():
            try:
                attempting.set()
                return execute(
                    other_owner,
                    "markets",
                    "activate",
                    market["id"],
                    uuid4().hex,
                    {
                        "expected_revision": 2,
                        "reason": "synthetic",
                    },
                )
            except CommerceConflict:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                execute(
                    owner,
                    "markets",
                    "revoke",
                    market["id"],
                    uuid4().hex,
                    {
                        "expected_revision": 2,
                        "reason": "synthetic",
                    },
                )
                future = pool.submit(activate)
                self.assertTrue(attempting.wait(5))
            self.assertIsNone(future.result(10))
        self.assertIsNone(Market.objects.get(pk=market["id"]).policy_id)

    def test_suspension_and_revocation_serialize_on_same_revision(self):
        owner = session_for(create_staff())
        other_owner = session_for(create_staff())
        reason = {"reason": "synthetic"}
        market = execute(
            owner,
            "markets",
            "create",
            None,
            uuid4().hex,
            {
                **reason,
                "country": "IN",
                "currency": "INR",
                "code": "india",
                "expected_revision": 0,
            },
        )
        target = market["id"]
        execute(
            owner,
            "markets",
            "approve",
            target,
            uuid4().hex,
            {
                **reason,
                "expected_revision": 1,
                "valid_until": timezone.now() + timedelta(hours=1),
                "evidence_reference": "synthetic reference",
                "rules": [{"pin": "100001", "allowed": True}],
            },
        )
        execute(
            owner,
            "markets",
            "activate",
            target,
            uuid4().hex,
            {
                **reason,
                "expected_revision": 2,
            },
        )
        attempting = Event()

        def revoke():
            try:
                attempting.set()
                return execute(
                    other_owner,
                    "markets",
                    "revoke",
                    target,
                    uuid4().hex,
                    {
                        **reason,
                        "expected_revision": 3,
                    },
                )
            except CommerceConflict:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                suspended = execute(
                    owner,
                    "markets",
                    "suspend",
                    target,
                    uuid4().hex,
                    {
                        **reason,
                        "expected_revision": 3,
                    },
                )
                future = pool.submit(revoke)
                self.assertTrue(attempting.wait(5))
            self.assertIsNone(future.result(10))
        self.assertEqual(Market.objects.get(pk=target).state, "suspended")
        revoked = execute(
            other_owner,
            "markets",
            "revoke",
            target,
            uuid4().hex,
            {
                **reason,
                "expected_revision": suspended["revision"],
            },
        )
        self.assertIsNone(revoked["approval_id"])

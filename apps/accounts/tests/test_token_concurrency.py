from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.db.models import QuerySet
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.models import AuthenticationEvent, CustomerToken, User
from apps.accounts.services import identity

from .helpers import PASSWORD

NEW_PASSWORD = "Orbit-Tulip-47-Cedar"


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class TokenConcurrencyTests(TransactionTestCase):
    def race(
        self,
        consumer: Callable[[str, str], None],
        purpose: CustomerToken.Purpose,
        password: str,
    ) -> User:
        user = User.objects.create_user(
            username="concurrent",
            email="concurrent@example.invalid",
            password=PASSWORD,
            email_verified_at=(
                timezone.now() if purpose == CustomerToken.Purpose.RESET else None
            ),
        )
        token = "T" * 43
        issued = CustomerToken.objects.create(
            user=user,
            purpose=purpose,
            digest=identity._token_digest(token),
            expires_at=timezone.now() + identity.TOKEN_TTL[purpose],
        )
        initial_reads = Barrier(2)
        first = QuerySet.first

        def synchronize_lookup(queryset: QuerySet):
            result = first(queryset)
            if queryset.model is CustomerToken and queryset.query.values_select == (
                "user_id",
            ):
                initial_reads.wait(timeout=15)
            return result

        def consume() -> str:
            try:
                consumer(token, password)
            except identity.InvalidToken:
                return "rejected"
            finally:
                connections.close_all()
            return "consumed"

        # Both connections read the unused token before either takes the user lock.
        with (
            patch.object(QuerySet, "first", synchronize_lookup),
            ThreadPoolExecutor(max_workers=2) as workers,
        ):
            outcomes = list(workers.map(lambda _: consume(), range(2), timeout=30))

        self.assertCountEqual(outcomes, ["consumed", "rejected"])
        issued.refresh_from_db()
        self.assertIsNotNone(issued.used_at)
        user.refresh_from_db()
        return user

    def test_verification_token_is_consumed_once(self):
        user = self.race(identity.verify_email, CustomerToken.Purpose.VERIFY, PASSWORD)
        self.assertIsNotNone(user.email_verified_at)
        self.assertEqual(
            AuthenticationEvent.objects.filter(
                user=user, event=AuthenticationEvent.Kind.VERIFIED
            ).count(),
            1,
        )

    def test_recovery_token_changes_password_and_revokes_sessions_once(self):
        user = self.race(
            identity.reset_password, CustomerToken.Purpose.RESET, NEW_PASSWORD
        )
        self.assertTrue(user.check_password(NEW_PASSWORD))
        self.assertEqual(user.session_generation, 1)
        self.assertEqual(
            AuthenticationEvent.objects.filter(
                user=user, event=AuthenticationEvent.Kind.PASSWORD_RESET
            ).count(),
            1,
        )

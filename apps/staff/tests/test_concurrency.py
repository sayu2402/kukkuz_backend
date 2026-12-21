from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from ..models import (
    Enrollment,
    RecoveryCode,
    StaffAuditEvent,
    StaffIdentity,
    StaffSession,
)
from ..services import identity, totp
from .helpers import KEY, PASSWORD, Role, create_staff, session_for


class StaffConcurrencyTests(TransactionTestCase):
    def test_two_owners_cannot_concurrently_disable_each_other(self):
        owners = [create_staff(), create_staff()]
        sessions = [session_for(owner) for owner in owners]
        start = Barrier(2)

        def disable(index):
            try:
                start.wait(timeout=10)
                identity.change_access(
                    sessions[index], owners[1 - index].pk, enabled=False
                )
                return "changed"
            except PermissionDenied:
                return "denied"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(
                list(workers.map(disable, range(2), timeout=20)), ["changed", "denied"]
            )
        self.assertEqual(
            StaffIdentity.objects.filter(enabled=True, role=Role.OWNER).count(), 1
        )
        self.assertEqual(
            StaffAuditEvent.objects.filter(
                event=StaffAuditEvent.Event.ACCESS_CHANGED
            ).count(),
            1,
        )

    @override_settings(STAFF_MFA_KEY=KEY)
    def test_concurrent_logins_cannot_replay_totp(self):
        staff = create_staff()
        now = timezone.now()
        code = totp.hotp(
            totp.seed(staff.pk, staff.totp_nonce), int(now.timestamp()) // 30
        )
        start = Barrier(2)

        def sign_in(index):
            try:
                start.wait(timeout=10)
                identity.login(staff.email, PASSWORD, code, prior_token=None)
                return "accepted"
            except PermissionDenied:
                return "denied"
            finally:
                connections.close_all()

        with (
            patch("apps.staff.services.totp.timezone.now", return_value=now),
            ThreadPoolExecutor(max_workers=2) as workers,
        ):
            outcomes = list(workers.map(sign_in, range(2), timeout=20))
        self.assertCountEqual(outcomes, ["accepted", "denied"])
        self.assertEqual(StaffSession.objects.filter(identity=staff).count(), 1)

    @override_settings(STAFF_MFA_KEY=KEY)
    def test_concurrent_recovery_consumes_the_code_once(self):
        staff = create_staff()
        session_for(staff)
        code = "R" * 27
        RecoveryCode.objects.create(
            identity=staff, digest=identity.digest("recovery-code", code)
        )
        start = Barrier(2)

        def recover(_):
            try:
                start.wait(timeout=10)
                identity.begin_recovery(staff.email, PASSWORD, code)
                return "accepted"
            except PermissionDenied:
                return "denied"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(recover, range(2), timeout=20))
        self.assertCountEqual(outcomes, ["accepted", "denied"])
        self.assertFalse(RecoveryCode.objects.filter(identity=staff).exists())
        self.assertFalse(StaffSession.objects.filter(identity=staff).exists())
        self.assertEqual(
            Enrollment.objects.get(identity=staff).purpose, Enrollment.Purpose.RECOVER
        )
        self.assertCountEqual(
            StaffAuditEvent.objects.values_list("event", flat=True),
            [
                StaffAuditEvent.Event.RECOVERY_STARTED,
                StaffAuditEvent.Event.RECOVERY_DENIED,
            ],
        )

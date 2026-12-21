from datetime import timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from ..models import (
    Enrollment,
    RecoveryCode,
    StaffIdentity,
    StaffSession,
)
from ..services import identity, totp
from .helpers import BASE, PASSWORD, Role, StaffAPITestCase, create_staff, session_for


class EnrollmentTests(StaffAPITestCase):
    def test_bootstrap_invitation_enrolls_and_login_requires_fresh_totp(self):
        email = "owner@example.invalid"
        with self.captureOnCommitCallbacks(execute=True):
            identity.bootstrap_owner(email)
        staff = StaffIdentity.objects.get(email=email)
        token = self.issued_token()
        self.assertNotEqual(Enrollment.objects.get().digest, token)
        self.assertFalse(staff.is_active)
        details = self.assert_envelope(self.write("enrollment/", {"token": token}), 200)
        self.assertTrue(details["data"]["secret"])
        with self.assertRaises(CommandError):
            call_command("invite_first_staff_owner", "unexpected@example.invalid")
        at = timezone.now()
        staff.totp_nonce = Enrollment.objects.get().nonce
        with patch("apps.staff.services.totp.timezone.now", return_value=at):
            response = self.write(
                "enrollment/confirm/",
                {"token": token, "password": PASSWORD, "code": self.code(staff, at)},
            )
        codes = self.assert_envelope(response, 200)["data"]["recovery_codes"]
        self.assertEqual(len(set(codes)), 8)
        self.assertFalse(RecoveryCode.objects.filter(digest__in=codes).exists())
        self.assertNotIn(identity.SESSION_COOKIE, response.cookies)
        self.assert_envelope(self.write("enrollment/", {"token": token}), 403)
        self.assert_envelope(self.login(staff, at=at), 403)
        with override_settings(STAFF_SESSION_COOKIE_SECURE=True):
            result = self.login(staff, at=at + timedelta(seconds=60))
        self.assertEqual(result.status_code, 204)
        self.assertEqual(result.content, b"")
        cookie = result.cookies[identity.SESSION_COOKIE]
        self.assertTrue(cookie["secure"] and cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Strict")
        self.assertEqual(cookie["path"], BASE)
        self.assertNotEqual(StaffSession.objects.get().digest, cookie.value)
        self.assert_envelope(self.client.get(BASE + "me/"), 200)
        self.assert_envelope(self.login(staff, at=at + timedelta(seconds=60)), 403)

    def test_invalid_expired_and_reissued_invites_and_weak_passwords(self):
        owner = create_staff()
        session_for(owner, self.client)
        result = self.assert_envelope(
            self.write(
                "identities/",
                {
                    "email": "new@example.invalid",
                    "role": Role.OPERATOR,
                },
            ),
            201,
        )
        invited = StaffIdentity.objects.get(pk=result["data"]["id"])
        old = self.issued_token()
        Enrollment.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assert_envelope(self.write("enrollment/", {"token": old}), 403)
        self.assertEqual(
            self.write(f"identities/{invited.pk}/invite/").status_code, 204
        )
        token = self.issued_token()
        self.assertNotEqual(old, token)
        self.assert_envelope(self.write("enrollment/", {"token": old}), 403)
        invited.totp_nonce = Enrollment.objects.get().nonce
        response = self.write(
            "enrollment/confirm/",
            {
                "token": token,
                "password": "weak",
                "code": self.code(invited),
            },
        )
        self.assertIn("password", self.assert_envelope(response, 400)["errors"])
        self.assertTrue(Enrollment.objects.filter(identity=invited).exists())

    def test_recovery_consumes_code_rotates_factor_and_revokes_all_sessions(self):
        staff = create_staff()
        existing = APIClient()
        session_for(staff, existing)
        session_for(staff, self.client)
        code = "R" * 27
        RecoveryCode.objects.create(
            identity=staff, digest=identity.digest("recovery-code", code)
        )
        data = {"email": staff.email, "password": PASSWORD, "recovery_code": code}
        result = self.assert_envelope(self.write("mfa/recover/", data), 200)["data"]
        self.assertFalse(StaffSession.objects.filter(identity=staff).exists())
        self.assert_envelope(existing.get(BASE + "me/"), 403)
        self.assert_envelope(self.write("mfa/recover/", data), 403)
        self.assert_envelope(self.write("enrollment/", {"token": result["token"]}), 403)
        pending = Enrollment.objects.get(identity=staff)
        self.assertNotEqual(staff.totp_nonce, pending.nonce)
        at = timezone.now()
        old_code = self.code(staff, at)
        new_secret = totp.seed(staff.pk, pending.nonce)
        payload = {
            "token": result["token"],
            "code": totp.hotp(new_secret, int(at.timestamp()) // 30),
        }
        response = self.write(
            "enrollment/confirm/", {**payload, "password": "incorrect"}
        )
        self.assert_envelope(response, 403)
        with patch("apps.staff.services.totp.timezone.now", return_value=at):
            response = self.write(
                "enrollment/confirm/", {**payload, "password": PASSWORD}
            )
        self.assertEqual(
            len(self.assert_envelope(response, 200)["data"]["recovery_codes"]), 8
        )
        staff.refresh_from_db()
        self.assertEqual(staff.totp_nonce, pending.nonce)
        self.assert_envelope(self.login(staff, at=at, code=old_code), 403)
        self.assert_envelope(
            self.write("enrollment/confirm/", {**payload, "password": PASSWORD}), 403
        )

    def test_expired_recovery_leaves_previous_factor_usable(self):
        staff = create_staff()
        code = "R" * 27
        RecoveryCode.objects.create(
            identity=staff, digest=identity.digest("recovery-code", code)
        )
        result = self.assert_envelope(
            self.write(
                "mfa/recover/",
                {"email": staff.email, "password": PASSWORD, "recovery_code": code},
            ),
            200,
        )["data"]
        pending = Enrollment.objects.get(identity=staff)
        pending.expires_at = timezone.now() - timedelta(seconds=1)
        pending.save(update_fields=["expires_at"])
        at = timezone.now()
        setup_code = totp.hotp(
            totp.seed(staff.pk, pending.nonce), int(at.timestamp()) // 30
        )
        self.assert_envelope(
            self.write(
                "enrollment/confirm/",
                {"token": result["token"], "password": PASSWORD, "code": setup_code},
            ),
            403,
        )
        nonce = staff.totp_nonce
        staff.refresh_from_db()
        self.assertEqual(staff.totp_nonce, nonce)
        self.assertEqual(self.login(staff).status_code, 204)

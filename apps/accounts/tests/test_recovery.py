from datetime import timedelta

from django.core import mail
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import AuthenticationEvent, CustomerToken

from .helpers import PASSWORD, AccountsTestCase

NEW_PASSWORD = "Orange-Wind-57-Pebble"


class RecoveryTests(AccountsTestCase):
    def forgot(self, email):
        return self.request("forgot-password", {"email": email})

    def reset(self, token, password=NEW_PASSWORD):
        return self.request(
            "reset-password", {"token": token, "new_password": password}
        )

    def test_forgot_is_generic_and_a_reset_revokes_existing_sessions(self):
        user = self.customer()
        other = APIClient(enforce_csrf_checks=True)
        self.login(user, client=other)
        eligible = self.forgot(user.email)
        unknown = self.forgot("unknown@example.invalid")
        self.assertEqual(eligible.status_code, 202)
        self.assertEqual(unknown.status_code, 202)
        self.assertEqual(eligible.json(), unknown.json())
        self.assertEqual(len(mail.outbox), 1)
        token = self.emailed_code()
        self.assertNotIn(token, eligible.content.decode())
        self.assertEqual(self.reset(token).status_code, 204)
        self.assertEqual(self.reset(token).status_code, 400)
        self.assertEqual(other.get("/api/v1/auth/me/").status_code, 403)
        self.assertEqual(self.login(user).status_code, 403)
        self.assertEqual(self.login(user, password=NEW_PASSWORD).status_code, 204)
        self.assertTrue(
            AuthenticationEvent.objects.filter(
                event=AuthenticationEvent.Kind.PASSWORD_RESET
            ).exists()
        )

    def test_expired_wrong_purpose_and_weak_reset_are_rejected(self):
        user = self.customer()
        self.forgot(user.email)
        token = self.emailed_code()
        self.assertEqual(
            self.request(
                "verify-email", {"token": token, "password": PASSWORD}
            ).status_code,
            400,
        )
        self.assertEqual(self.reset(token, "password").status_code, 400)
        self.assertIsNone(CustomerToken.objects.get().used_at)
        CustomerToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.reset(token).status_code, 400)

    def test_email_owner_can_recover_a_pending_registration(self):
        user = self.customer(verified=False)
        self.request("resend-verification", {"email": user.email})
        old_verification = self.emailed_code()
        self.forgot(user.email)
        self.assertEqual(self.reset(self.emailed_code()).status_code, 204)
        fresh_verification = self.emailed_code()
        self.assertNotEqual(fresh_verification, old_verification)
        self.assertEqual(self.login(user, password=NEW_PASSWORD).status_code, 403)
        self.assertEqual(
            self.request(
                "verify-email", {"token": old_verification, "password": PASSWORD}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.request(
                "verify-email", {"token": fresh_verification, "password": NEW_PASSWORD}
            ).status_code,
            204,
        )
        self.assertEqual(self.login(user, password=NEW_PASSWORD).status_code, 204)

    def test_inactive_and_staff_accounts_get_no_recovery_email(self):
        for user in (
            self.customer("inactive@example.invalid", is_active=False),
            self.customer("staff@example.invalid", is_staff=True),
        ):
            self.assertEqual(self.forgot(user.email).status_code, 202)
        self.assertFalse(mail.outbox)

    def test_change_password_checks_current_secret_and_invalidates_pending_reset(self):
        user = self.customer()
        self.login(user)
        self.forgot(user.email)
        token = self.emailed_code()
        self.assertEqual(
            self.request(
                "change-password",
                {
                    "current_password": "incorrect",
                    "new_password": NEW_PASSWORD,
                },
            ).status_code,
            403,
        )
        response = self.request(
            "change-password",
            {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)
        self.assertEqual(self.reset(token).status_code, 400)
        self.assertEqual(self.login(user, password=NEW_PASSWORD).status_code, 204)

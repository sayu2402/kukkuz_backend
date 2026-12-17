from datetime import timedelta

from django.core import mail
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.accounts.models import AuthenticationEvent, CustomerToken, User

from .helpers import PASSWORD, AccountsTestCase


class RegistrationTests(AccountsTestCase):
    def register(self, email=" Person@Example.invalid ", **extra):
        return self.request(
            "register",
            {"email": email, "password": PASSWORD, "first_name": "Person", **extra},
        )

    def test_registration_normalizes_and_hashes_and_sends_only_by_email(self):
        response = self.register()
        self.assertEqual(response.status_code, 202)
        user = User.objects.get()
        self.assertEqual(user.email, "person@example.invalid")
        self.assertTrue(user.check_password(PASSWORD))
        self.assertNotEqual(user.username, user.email)
        self.assertIsNone(user.email_verified_at)
        self.assertTrue(user.is_active)
        self.assertNotIn("sessionid", response.cookies)
        self.assertEqual(mail.outbox[0].to, [user.email])
        token = self.emailed_code()
        self.assertNotIn(token, response.content.decode())
        self.assertNotEqual(CustomerToken.objects.get().digest, token)
        self.assertEqual(
            AuthenticationEvent.objects.get().event, AuthenticationEvent.Kind.REGISTERED
        )

    def test_duplicate_and_case_variant_have_same_response_and_do_not_replace_password(
        self,
    ):
        first = self.register()
        originals = len(mail.outbox)
        for address in ["person@example.invalid", "PERSON@EXAMPLE.INVALID"]:
            response = self.register(address, password="Comet-Ridge-81-Echo")
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json(), first.json())
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(len(mail.outbox), originals)
        self.assertTrue(User.objects.get().check_password(PASSWORD))

    def test_invalid_email_password_and_privileged_fields_are_rejected(self):
        for data in [
            {"email": "invalid", "password": PASSWORD},
            {"email": "person@example.invalid", "password": "123"},
            {"email": "person@example.invalid", "password": PASSWORD, "is_staff": True},
            {
                "email": "person@example.invalid",
                "password": PASSWORD,
                "is_active": False,
            },
        ]:
            with self.subTest(data_fields=tuple(data)):
                self.assertEqual(self.request("register", data).status_code, 400)
        self.assertFalse(User.objects.exists())

    def test_database_enforces_required_unique_email(self):
        self.customer()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.customer("CUSTOMER@example.invalid")
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create_user(username="invalid-user", email=" ")


class VerificationTests(AccountsTestCase):
    def register(self):
        self.request(
            "register", {"email": "person@example.invalid", "password": PASSWORD}
        )
        return User.objects.get(), self.emailed_code()

    def test_verification_requires_both_email_proof_and_registration_password(self):
        user, token = self.register()
        self.assertEqual(
            self.request(
                "verify-email", {"token": token, "password": "incorrect"}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.request(
                "verify-email", {"token": token, "password": PASSWORD}
            ).status_code,
            204,
        )
        user.refresh_from_db()
        self.assertIsNotNone(user.email_verified_at)
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)
        self.assertEqual(self.login(user).status_code, 204)
        self.assertEqual(
            self.request(
                "verify-email", {"token": token, "password": PASSWORD}
            ).status_code,
            400,
        )

    def test_invalid_and_expired_codes_are_rejected(self):
        _, token = self.register()
        self.assertEqual(
            self.request(
                "verify-email", {"token": "A" * 43, "password": PASSWORD}
            ).status_code,
            400,
        )
        CustomerToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(
            self.request(
                "verify-email", {"token": token, "password": PASSWORD}
            ).status_code,
            400,
        )

    def test_resend_is_generic_and_rotates_code_after_cooldown(self):
        user, first = self.register()
        eligible = {"email": user.email}
        first_response = self.request("resend-verification", eligible)
        self.assertEqual(len(mail.outbox), 1)
        CustomerToken.objects.update(expires_at=timezone.now() + timedelta(hours=23))
        second_response = self.request("resend-verification", eligible)
        self.assertEqual(len(mail.outbox), 2)
        unknown = self.request(
            "resend-verification", {"email": "unknown@example.invalid"}
        )
        self.assertEqual(second_response.status_code, 202)
        self.assertEqual(first_response.json(), second_response.json())
        self.assertEqual(unknown.json(), second_response.json())
        self.assertEqual(
            self.request(
                "verify-email", {"token": first, "password": PASSWORD}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.request(
                "verify-email", {"token": self.emailed_code(), "password": PASSWORD}
            ).status_code,
            204,
        )

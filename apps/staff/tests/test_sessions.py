from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.utils import timezone
from redis.exceptions import ConnectionError
from rest_framework.test import APIClient

from apps.accounts.models import User

from ..models import (
    StaffSession,
)
from ..services import identity
from .helpers import BASE, PASSWORD, StaffAPITestCase, create_staff, session_for


class StaffSessionTests(StaffAPITestCase):
    def test_csrf_invalid_credentials_and_redis_failure_are_safe(self):
        staff = create_staff()
        payload = {"email": staff.email, "password": PASSWORD, "code": self.code(staff)}
        missing = self.assert_envelope(self.write("login/", payload, csrf=False), 403)
        wrong = self.assert_envelope(
            self.write("login/", {**payload, "password": "incorrect"}), 403
        )
        unknown = self.assert_envelope(
            self.write("login/", {**payload, "email": "unknown@example.invalid"}), 403
        )
        self.assertEqual(missing, wrong)
        self.assertEqual(wrong, unknown)
        response = self.write(
            "login/",
            payload,
            secure=True,
            HTTP_ORIGIN="https://untrusted.example.invalid",
        )
        self.assert_envelope(response, 403)
        with patch(
            "apps.staff.services.limits.Redis.from_url",
            side_effect=ConnectionError("private message"),
        ):
            response = self.write("login/", payload)
        self.assert_envelope(response, 503)
        self.assertNotContains(response, "private message", status_code=503)
        staff.refresh_from_db()
        self.assertEqual(staff.last_totp_step, -1)

    def test_email_limit_is_shared_across_operations_and_source_addresses(self):
        staff = create_staff()
        for attempt in range(12):
            route = "login/" if attempt < 6 else "mfa/recover/"
            wrong = {"code": "000000"} if attempt < 6 else {"recovery_code": "R" * 27}
            response = self.write(
                route,
                {"email": staff.email.upper(), "password": "wrong", **wrong},
                REMOTE_ADDR=f"192.0.2.{attempt + 1}",
            )
            self.assert_envelope(response, 403)
        response = self.write(
            "login/",
            {"email": staff.email, "password": PASSWORD, "code": self.code(staff)},
        )
        self.assert_envelope(response, 429)
        self.assertGreater(int(response.headers["Retry-After"]), 0)

    def test_staff_and_customer_sessions_are_mutually_exclusive_even_for_same_email(
        self,
    ):
        customer = User.objects.create_user(
            username="customer",
            email="shared@example.invalid",
            password=PASSWORD,
            email_verified_at=timezone.now(),
        )
        staff = create_staff(email=customer.email)
        session_for(staff, self.client)
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)
        customer_client = APIClient(enforce_csrf_checks=True)
        csrf = customer_client.get("/api/v1/auth/csrf/").json()["data"]["csrf_token"]
        login = customer_client.post(
            "/api/v1/auth/login/",
            {"email": customer.email, "password": PASSWORD},
            format="json",
            HTTP_X_CSRFTOKEN=csrf,
        )
        self.assertEqual(login.status_code, 204)
        self.assert_envelope(customer_client.get(BASE + "me/"), 403)
        cookie = customer_client.cookies[settings.SESSION_COOKIE_NAME].value
        customer_client.cookies[identity.SESSION_COOKIE] = cookie
        self.assert_envelope(customer_client.get(BASE + "me/"), 403)
        self.assertEqual(customer_client.get("/api/v1/auth/me/").status_code, 200)

    def test_logout_expiry_and_explicit_all_session_revocation(self):
        staff = create_staff()
        other = APIClient()
        first = session_for(staff, self.client)
        second = session_for(staff, other)
        self.assertEqual(self.write("logout/").status_code, 204)
        self.assertFalse(StaffSession.objects.filter(pk=first.pk).exists())
        self.assertTrue(StaffSession.objects.filter(pk=second.pk).exists())
        expired = APIClient()
        session_for(staff, expired, expiry=timezone.now() - timedelta(seconds=1))
        self.assert_envelope(expired.get(BASE + "me/"), 403)
        session_for(staff, self.client)
        self.assertEqual(self.write("sessions/revoke/").status_code, 204)
        self.assert_envelope(other.get(BASE + "me/"), 403)
        self.assertFalse(StaffSession.objects.filter(identity=staff).exists())

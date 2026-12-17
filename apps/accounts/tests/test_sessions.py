from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import override_settings
from django.utils import timezone
from redis.exceptions import ConnectionError
from rest_framework.test import APIClient

from apps.accounts.services.identity import SESSION_GENERATION_KEY
from apps.accounts.services.limits import IDENTITY_LIMIT

from .helpers import PASSWORD, AccountsTestCase


class SessionTests(AccountsTestCase):
    def test_login_rotates_and_uses_http_only_same_site_cookie(self):
        user = self.customer()
        original = self.client.session.session_key
        response = self.login(user)
        self.assertEqual(response.status_code, 204)
        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertNotEqual(cookie.value, original)
        self.assertFalse(Session.objects.filter(session_key=original).exists())
        self.assertEqual(self.login(user).status_code, 204)
        self.assertNotEqual(self.client.session.session_key, cookie.value)

    @override_settings(SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True)
    def test_secure_cookies_and_restricted_origin(self):
        user = self.customer()
        result = self.login(user, secure=True, HTTP_ORIGIN="https://testserver")
        self.assertEqual(result.status_code, 204)
        self.assertTrue(result.cookies[settings.SESSION_COOKIE_NAME]["secure"])
        result = self.login(user, secure=True, HTTP_ORIGIN="https://outside.example")
        self.assertEqual(result.status_code, 403)

    def test_invalid_unverified_inactive_and_unknown_logins_are_generic(self):
        eligible = self.customer("active@example.invalid")
        unverified = self.customer("pending@example.invalid", verified=False)
        inactive = self.customer("disabled@example.invalid", is_active=False)
        responses = [
            self.login(eligible, password="incorrect"),
            self.login(unverified),
            self.login(inactive),
            self.request(
                "login", {"email": "unknown@example.invalid", "password": PASSWORD}
            ),
        ]
        for response in responses:
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json(), responses[0].json())
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)

    def test_login_and_authenticated_writes_require_csrf(self):
        user = self.customer()
        response = self.request(
            "login", {"email": user.email, "password": PASSWORD}, csrf=False
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)
        self.assertEqual(self.login(user).status_code, 204)
        self.assertEqual(
            self.request(
                "me", {"first_name": "Bad"}, method="patch", csrf=False
            ).status_code,
            403,
        )
        self.assertEqual(self.request("logout", csrf=False).status_code, 403)

    def test_login_rate_limits_by_normalized_identity_and_returns_retry_after(self):
        user = self.customer()
        for count in range(IDENTITY_LIMIT):
            response = self.request(
                "login", {"email": user.email.upper(), "password": "wrong"}
            )
            self.assertEqual(response.status_code, 403)
        response = self.login(user)
        self.assertEqual(response.status_code, 429)
        self.assertGreater(int(response.headers["Retry-After"]), 0)

    def test_recovery_rate_limit_is_the_same_for_unknown_accounts(self):
        for _ in range(IDENTITY_LIMIT):
            self.assertEqual(
                self.request(
                    "forgot-password", {"email": "unknown@example.invalid"}
                ).status_code,
                202,
            )
        self.assertEqual(
            self.request(
                "forgot-password", {"email": "unknown@example.invalid"}
            ).status_code,
            429,
        )

    @patch(
        "apps.accounts.services.limits.Redis.from_url",
        side_effect=ConnectionError("private"),
    )
    def test_rate_limit_failure_fails_closed(self, redis):
        user = self.customer()
        response = self.login(user)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["message"], "Service temporarily unavailable.")
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)

    def test_profile_is_self_scoped_and_only_names_are_writable(self):
        user = self.customer()
        other = self.customer("other@example.invalid", first_name="Other")
        self.login(user)
        response = self.client.get("/api/v1/auth/me/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        profile = response.json()["data"]
        self.assertEqual(profile["email"], user.email)
        self.assertNotIn("is_staff", profile)
        self.assertNotIn("password", profile)
        for field, value in {
            "email": other.email,
            "user_id": other.pk,
            "is_staff": True,
            "is_active": False,
            "email_verified_at": None,
            "session_generation": 999,
        }.items():
            self.assertEqual(
                self.request("me", {field: value}, method="patch").status_code, 400
            )
        self.assertEqual(
            self.client.get(f"/api/v1/auth/me/{other.pk}/").status_code, 404
        )
        updated = self.request("me", {"first_name": "New"}, method="patch")
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["data"]["first_name"], "New")
        other.refresh_from_db()
        self.assertEqual(other.first_name, "Other")

    def test_staff_and_superusers_cannot_use_customer_authentication(self):
        for i, flags in enumerate(({"is_staff": True}, {"is_superuser": True})):
            user = self.customer(f"staff{i}@example.invalid", **flags)
            self.assertEqual(self.login(user).status_code, 403)
            self.client.force_login(user)
            session = self.client.session
            session[SESSION_GENERATION_KEY] = user.session_generation
            session.save()
            self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)
            self.client.logout()
        self.assertEqual(self.client.get("/admin/").status_code, 404)

    def test_logout_deletes_current_session_and_server_expiry_is_enforced(self):
        user = self.customer()
        self.login(user)
        key = self.client.session.session_key
        self.assertEqual(self.request("logout").status_code, 204)
        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.login(user)
        Session.objects.filter(session_key=self.client.session.session_key).update(
            expire_date=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)

    def test_session_revocation_and_deactivation_block_existing_sessions(self):
        user = self.customer()
        other = APIClient(enforce_csrf_checks=True)
        self.login(user)
        self.login(user, client=other)
        self.assertEqual(self.request("sessions/revoke").status_code, 204)
        self.assertEqual(other.get("/api/v1/auth/me/").status_code, 403)
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)
        self.login(user)
        User = type(user)
        User.objects.filter(pk=user.pk).update(is_active=False)
        self.assertEqual(self.client.get("/api/v1/auth/me/").status_code, 403)

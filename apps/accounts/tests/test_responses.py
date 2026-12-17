from unittest.mock import patch

from django.conf import settings
from redis.exceptions import ConnectionError
from rest_framework.exceptions import Throttled

from apps.accounts.models import User

from .helpers import PASSWORD, AccountsTestCase

ACCEPTED_MESSAGE = "If this request is eligible, check your email."
NEW_PASSWORD = "Amber-Harbor-46-Pebble"


class CustomerResponseTests(AccountsTestCase):
    def assert_envelope(self, response, code, *, message=None, errors=None):
        self.assertEqual(response.status_code, code)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        body = response.json()
        self.assertEqual(
            set(body), {"status", "status_code", "message", "data", "errors"}
        )
        self.assertIs(body["status"], code < 300)
        self.assertEqual(body["status_code"], code)
        self.assertIsInstance(body["message"], str)
        if message is not None:
            self.assertEqual(body["message"], message)
        if code >= 400:
            self.assertEqual(body["data"], {})
        if errors is not None:
            self.assertEqual(body["errors"], errors)
        return body["data"]

    def assert_no_content(self, response):
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_all_twelve_customer_operations_preserve_their_success_contracts(self):
        csrf = self.client.get("/api/v1/auth/csrf/")
        token_data = self.assert_envelope(csrf, 200, errors={})
        self.assertEqual(set(token_data), {"csrf_token"})
        self.assertTrue(token_data["csrf_token"])
        self.assertIn(settings.CSRF_COOKIE_NAME, csrf.cookies)
        self.assertIn("Cookie", csrf.headers["Vary"])

        email = "envelope@example.invalid"
        register = self.request("register", {"email": email, "password": PASSWORD})
        verify_token = self.emailed_code()
        resend = self.request("resend-verification", {"email": email})
        for response in (register, resend):
            self.assertEqual(
                self.assert_envelope(
                    response, 202, message=ACCEPTED_MESSAGE, errors={}
                ),
                {},
            )
            self.assertNotContains(response, verify_token, status_code=202)

        self.assert_no_content(
            self.request("verify-email", {"token": verify_token, "password": PASSWORD})
        )
        user = User.objects.get(email=email)
        login = self.login(user)
        self.assert_no_content(login)
        session = login.cookies[settings.SESSION_COOKIE_NAME]
        self.assertTrue(session["httponly"])
        self.assertEqual(session["samesite"], "Lax")

        profile = self.assert_envelope(
            self.client.get("/api/v1/auth/me/"), 200, errors={}
        )
        self.assertEqual(profile["email"], email)
        self.assertNotIn("password", profile)
        updated = self.request("me", {"first_name": "Customer"}, method="patch")
        self.assertEqual(
            self.assert_envelope(updated, 200, errors={})["first_name"], "Customer"
        )

        logout = self.request("logout")
        self.assert_no_content(logout)
        self.assertEqual(logout.cookies[settings.SESSION_COOKIE_NAME]["max-age"], 0)
        self.assert_no_content(self.login(user))

        change = self.request(
            "change-password",
            {"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        )
        self.assert_no_content(change)
        forgot = self.request("forgot-password", {"email": email})
        self.assertEqual(
            self.assert_envelope(forgot, 202, message=ACCEPTED_MESSAGE, errors={}), {}
        )
        reset_token = self.emailed_code()
        self.assertNotContains(forgot, reset_token, status_code=202)
        self.assert_no_content(
            self.request(
                "reset-password", {"token": reset_token, "new_password": PASSWORD}
            )
        )
        self.assert_no_content(self.login(user))
        self.assert_no_content(self.request("sessions/revoke"))

    def test_validation_envelopes_preserve_field_and_non_field_errors(self):
        response = self.request("login", {"email": "bad-address"})
        self.assert_envelope(response, 400, message="Validation error.")
        self.assertEqual(set(response.json()["errors"]), {"email", "password"})
        for errors in response.json()["errors"].values():
            self.assertTrue(errors)
            self.assertTrue(all(isinstance(error, str) for error in errors))
        self.assert_envelope(
            self.request("login", {"unexpected": "untrusted"}),
            400,
            message="Validation error.",
            errors={"non_field_errors": ["Unexpected request fields."]},
        )
        self.assert_envelope(
            self.request("verify-email", {"token": "A" * 43, "password": PASSWORD}),
            400,
            errors={"non_field_errors": ["Invalid or expired code."]},
        )

    def test_parser_negotiation_methods_and_security_errors_use_the_envelope(self):
        csrf = self.client.get("/api/v1/auth/csrf/").json()["data"]["csrf_token"]
        request_headers = {"HTTP_X_CSRFTOKEN": csrf}
        malformed = self.client.post(
            "/api/v1/auth/login/",
            data='{"password":"malformed-input-marker"',
            content_type="application/json",
            **request_headers,
        )
        self.assert_envelope(malformed, 400, message="Malformed JSON.", errors={})
        self.assertNotContains(malformed, "malformed-input-marker", status_code=400)
        media = self.client.post(
            "/api/v1/auth/login/",
            data="plain text",
            content_type="text/plain",
            **request_headers,
        )
        self.assert_envelope(media, 415, errors={})
        accept = self.client.get("/api/v1/auth/csrf/", HTTP_ACCEPT="text/plain")
        self.assert_envelope(accept, 406, errors={})
        method = self.client.get("/api/v1/auth/login/")
        self.assert_envelope(method, 405, errors={})
        self.assertEqual(method.headers["Allow"], "POST, OPTIONS")
        anonymous = self.client.get("/api/v1/auth/me/")
        csrf_denied = self.request("login", csrf=False)
        credentials = self.request(
            "login",
            {"email": "absent@example.invalid", "password": "private-input-marker"},
        )
        for response in (anonymous, csrf_denied, credentials):
            self.assert_envelope(response, 403, message="Access denied.", errors={})
            self.assertNotContains(response, "private-input-marker", status_code=403)
            self.assertNotContains(response, csrf, status_code=403)

    def test_throttling_and_unavailable_dependencies_are_sanitized(self):
        with patch("apps.accounts.views.enforce_limit", side_effect=Throttled(wait=11)):
            throttled = self.request(
                "forgot-password", {"email": "customer@example.invalid"}
            )
        self.assert_envelope(throttled, 429, errors={})
        self.assertEqual(throttled.headers["Retry-After"], "11")
        with patch(
            "apps.accounts.services.limits.Redis.from_url",
            side_effect=ConnectionError("private-dependency-marker"),
        ):
            unavailable = self.request(
                "forgot-password", {"email": "customer@example.invalid"}
            )
        self.assert_envelope(unavailable, 503, errors={})
        self.assertNotContains(
            unavailable, "private-dependency-marker", status_code=503
        )

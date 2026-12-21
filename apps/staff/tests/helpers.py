from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.hashers import make_password
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from ..models import (
    StaffIdentity,
    StaffSession,
)
from ..services import identity, totp

PASSWORD = "Quartz-Grove-93-Glider"
KEY = "b1" * 32
BASE = "/api/v1/staff/"
Role = StaffIdentity.Role


def create_staff(role=Role.OWNER, *, email=None):
    return StaffIdentity.objects.create(
        email=email or f"{uuid4().hex}@example.invalid",
        role=role,
        password_hash=make_password(PASSWORD),
        totp_nonce=uuid4(),
    )


def session_for(staff, client=None, *, expiry=None):
    raw = "A" + uuid4().hex + uuid4().hex[:10]
    session = StaffSession.objects.create(
        identity=staff,
        digest=identity.digest("session", raw),
        expires_at=expiry or timezone.now() + timedelta(hours=1),
    )
    if client is not None:
        client.cookies[identity.SESSION_COOKIE] = raw
    return session


@override_settings(
    STAFF_MFA_KEY=KEY, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"
)
class StaffAPITestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            override_settings(
                STAFF_RATE_PREFIX=f"kukkuz:test-staff:{uuid4().hex}",
                CUSTOMER_RATE_PREFIX=f"kukkuz:test-staff-customer:{uuid4().hex}",
            )
        )
        self.client = APIClient(enforce_csrf_checks=True)

    def write(
        self, route, payload=None, *, method="post", client=None, csrf=True, **headers
    ):
        client = self.client if client is None else client
        if csrf:
            result = client.get(BASE + "csrf/")
            headers["HTTP_X_CSRFTOKEN"] = result.json()["data"]["csrf_token"]
        with self.captureOnCommitCallbacks(execute=True):
            return getattr(client, method)(
                BASE + route, payload or {}, format="json", **headers
            )

    def assert_envelope(self, response, status):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        data = response.json()
        self.assertEqual(
            set(data), {"status", "status_code", "message", "data", "errors"}
        )
        self.assertIs(data["status"], status < 300)
        self.assertEqual(data["status_code"], status)
        return data

    def code(self, staff, at=None):
        at = at or timezone.now()
        return totp.hotp(
            totp.seed(staff.pk, staff.totp_nonce), int(at.timestamp()) // 30
        )

    def login(self, staff, *, client=None, at=None, code=None):
        at = at or timezone.now()
        with patch("apps.staff.services.totp.timezone.now", return_value=at):
            return self.write(
                "login/",
                {
                    "email": staff.email,
                    "password": PASSWORD,
                    "code": code or self.code(staff, at),
                },
                client=client,
            )

    def issued_token(self):
        return mail.outbox[-1].body.splitlines()[0].split(": ", 1)[1]

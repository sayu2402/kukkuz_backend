from uuid import uuid4

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User

PASSWORD = "Lime-Wooden-28-Meteor"


class AccountsTestCase(TestCase):
    def setUp(self):
        self.enterContext(
            override_settings(
                EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                CUSTOMER_RATE_PREFIX=f"kukkuz:test-auth:{uuid4().hex}",
            )
        )
        self.client = APIClient(enforce_csrf_checks=True)

    def request(
        self, route, data=None, *, client=None, method="post", csrf=True, **kwargs
    ):
        client = client if client is not None else self.client
        if csrf:
            response = client.get("/api/v1/auth/csrf/", **kwargs)
            kwargs["HTTP_X_CSRFTOKEN"] = response.json()["data"]["csrf_token"]
        with self.captureOnCommitCallbacks(execute=True):
            return getattr(client, method)(
                f"/api/v1/auth/{route}/", data or {}, format="json", **kwargs
            )

    def customer(self, email="customer@example.invalid", *, verified=True, **kwargs):
        return User.objects.create_user(
            username=uuid4().hex,
            email=email,
            password=PASSWORD,
            email_verified_at=timezone.now() if verified else None,
            **kwargs,
        )

    def login(self, user, *, client=None, password=PASSWORD, **kwargs):
        return self.request(
            "login",
            {"email": user.email, "password": password},
            client=client,
            **kwargs,
        )

    def emailed_code(self):
        return mail.outbox[-1].body.split()[2]

import re

from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework.authentication import SessionAuthentication
from rest_framework.request import Request

from .models import StaffIdentity, StaffSession
from .services.identity import SESSION_COOKIE, digest

COOKIE_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")


class StaffSessionAuthentication(SessionAuthentication):
    @sensitive_variables()
    def authenticate(
        self, request: Request
    ) -> tuple[StaffIdentity, StaffSession] | None:
        self.enforce_csrf(request)
        token = request.COOKIES.get(SESSION_COOKIE, "")
        if not COOKIE_TOKEN.fullmatch(token):
            return None
        session = (
            StaffSession.objects.select_related("identity")
            .filter(
                digest=digest("session", token),
                expires_at__gt=timezone.now(),
                identity__enabled=True,
                identity__totp_nonce__isnull=False,
            )
            .first()
        )
        if session is None:
            return None
        return session.identity, session


class StaffSessionSchema(OpenApiAuthenticationExtension):
    target_class = StaffSessionAuthentication
    name = "staffSession"

    def get_security_definition(self, auto_schema):
        return {"type": "apiKey", "in": "cookie", "name": SESSION_COOKIE}

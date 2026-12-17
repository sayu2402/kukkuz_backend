from django.conf import settings
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework.authentication import SessionAuthentication

from .services.identity import SESSION_GENERATION_KEY, is_customer


class CustomerSessionAuthentication(SessionAuthentication):
    def authenticate(self, request):
        # DRF's default session authenticator checks CSRF only after authentication.
        self.enforce_csrf(request)
        django_request = request._request
        user = django_request.user
        if not is_customer(user):
            return None
        if (
            django_request.session.get(SESSION_GENERATION_KEY)
            != user.session_generation
        ):
            return None
        return user, None


class CustomerSessionSchema(OpenApiAuthenticationExtension):
    target_class = CustomerSessionAuthentication
    name = "customerSession"

    def get_security_definition(self, auto_schema):
        return {"type": "apiKey", "in": "cookie", "name": settings.SESSION_COOKIE_NAME}

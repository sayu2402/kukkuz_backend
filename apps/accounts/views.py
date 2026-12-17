from django.contrib.auth import logout
from django.core.exceptions import ValidationError as DjangoValidationError
from django.middleware.csrf import get_token
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from common.api.responses import success_response
from common.api.schemas import ErrorEnvelope, success_schema
from common.api.views import BusinessAPIView

from .authentication import CustomerSessionAuthentication
from .models import CustomerToken
from .permissions import IsCustomer
from .serializers import (
    ChangePasswordSerializer,
    CsrfSerializer,
    CustomerProfileSerializer,
    EmailSerializer,
    LoginSerializer,
    ProfileFields,
    RegistrationSerializer,
    ResetSerializer,
    VerificationSerializer,
)
from .services import identity
from .services.limits import enforce_limit

CSRF_HEADER = OpenApiParameter(
    "X-CSRFToken", str, OpenApiParameter.HEADER, required=True
)
ACCEPTED_MESSAGE = "If this request is eligible, check your email."
ACCEPTED = success_schema("CustomerRequestAccepted")
CSRF = success_schema("CustomerCsrfResponse", CsrfSerializer())
PROFILE = success_schema("CustomerProfileResponse", CustomerProfileSerializer())
COMMON_ERRORS = {406: ErrorEnvelope, 500: ErrorEnvelope}
INPUT_ERRORS = {code: ErrorEnvelope for code in (400, 415, 429, 503)}
CACHE_CONTROL = OpenApiParameter(
    "Cache-Control",
    str,
    OpenApiParameter.HEADER,
    response=True,
    description="Customer authentication responses use no-store.",
)
ALLOW = OpenApiParameter(
    "Allow",
    str,
    OpenApiParameter.HEADER,
    response=True,
    description="Methods allowed on this route.",
)
RETRY_AFTER = OpenApiParameter(
    "Retry-After",
    int,
    OpenApiParameter.HEADER,
    response=[429],
    description="Seconds before retrying.",
)


def cookie_header(code: int) -> OpenApiParameter:
    return OpenApiParameter(
        "Set-Cookie",
        str,
        OpenApiParameter.HEADER,
        response=[code],
        description="Sets, rotates, or clears cookies as applicable to the operation.",
    )


def protected_write(*, request=None, responses=None, auth=None, sets_cookie=False):
    errors = {
        403: ErrorEnvelope,
        **COMMON_ERRORS,
        **(INPUT_ERRORS if request is not None else {}),
    }
    headers = [CSRF_HEADER, CACHE_CONTROL, ALLOW]
    if request is not None:
        headers.append(RETRY_AFTER)
    if sets_cookie:
        headers.append(cookie_header(204))
    return extend_schema(
        request=request,
        responses={**errors, **(responses or {204: None})},
        parameters=headers,
        auth=auth,
        tags=["customer-auth"],
    )


class CustomerView(BusinessAPIView):
    authentication_classes = [CustomerSessionAuthentication]
    parser_classes = [JSONParser]
    permission_classes = [IsCustomer]
    operation = None

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store"
        return response

    def validated(self, request, serializer_class):
        enforce_limit(
            self.operation, "address", request.META.get("REMOTE_ADDR") or "unknown"
        )
        serializer = serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "email" in data:
            enforce_limit(self.operation, "email", data["email"])
        elif "token" in data:
            enforce_limit(self.operation, "token", data["token"])
        elif request.user.is_authenticated:
            enforce_limit(self.operation, "customer", str(request.user.pk))
        return data

    def handle_exception(self, exc):
        if isinstance(exc, identity.InvalidToken):
            exc = ValidationError({"non_field_errors": ["Invalid or expired code."]})
        elif isinstance(exc, identity.InvalidCredentials):
            exc = PermissionDenied("Invalid credentials or session.")
        elif isinstance(exc, DjangoValidationError):
            exc = ValidationError({"new_password": exc.messages})
        return super().handle_exception(exc)


class PublicCustomerView(CustomerView):
    permission_classes = [AllowAny]


class CsrfView(PublicCustomerView):
    @extend_schema(
        responses={200: CSRF, **COMMON_ERRORS},
        parameters=[CACHE_CONTROL, ALLOW, cookie_header(200)],
        auth=[],
        tags=["customer-auth"],
    )
    def get(self, request):
        return success_response({"csrf_token": get_token(request._request)})


class RegistrationView(PublicCustomerView):
    operation = "register"

    @protected_write(request=RegistrationSerializer, responses={202: ACCEPTED}, auth=[])
    def post(self, request):
        identity.register(**self.validated(request, RegistrationSerializer))
        return success_response(
            message=ACCEPTED_MESSAGE, status_code=status.HTTP_202_ACCEPTED
        )


class VerificationView(PublicCustomerView):
    operation = "verify"

    @protected_write(request=VerificationSerializer, auth=[])
    def post(self, request):
        identity.verify_email(**self.validated(request, VerificationSerializer))
        return Response(status=status.HTTP_204_NO_CONTENT)


class SendVerificationView(PublicCustomerView):
    operation = "resend"

    @protected_write(request=EmailSerializer, responses={202: ACCEPTED}, auth=[])
    def post(self, request):
        data = self.validated(request, EmailSerializer)
        identity.send_token(data["email"], CustomerToken.Purpose.VERIFY)
        return success_response(
            message=ACCEPTED_MESSAGE, status_code=status.HTTP_202_ACCEPTED
        )


class LoginView(PublicCustomerView):
    operation = "login"

    @protected_write(request=LoginSerializer, auth=[], sets_cookie=True)
    def post(self, request):
        identity.start_session(
            request._request, **self.validated(request, LoginSerializer)
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class LogoutView(CustomerView):
    @protected_write(sets_cookie=True)
    def post(self, request):
        identity.end_session(request._request, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProfileView(CustomerView):
    operation = "profile-update"

    @extend_schema(
        responses={200: PROFILE, 403: ErrorEnvelope, **COMMON_ERRORS},
        parameters=[CACHE_CONTROL, ALLOW],
        tags=["customer-auth"],
    )
    def get(self, request):
        return success_response(CustomerProfileSerializer(request.user).data)

    @protected_write(request=ProfileFields, responses={200: PROFILE})
    def patch(self, request):
        user = identity.update_profile(
            request.user, self.validated(request, ProfileFields)
        )
        return success_response(CustomerProfileSerializer(user).data)


class ChangePasswordView(CustomerView):
    operation = "change-password"

    @protected_write(request=ChangePasswordSerializer, sets_cookie=True)
    def post(self, request):
        data = self.validated(request, ChangePasswordSerializer)
        identity.change_password(
            request.user, data["current_password"], data["new_password"]
        )
        logout(request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ForgotPasswordView(PublicCustomerView):
    operation = "forgot-password"

    @protected_write(request=EmailSerializer, responses={202: ACCEPTED}, auth=[])
    def post(self, request):
        data = self.validated(request, EmailSerializer)
        identity.send_token(data["email"], CustomerToken.Purpose.RESET)
        return success_response(
            message=ACCEPTED_MESSAGE, status_code=status.HTTP_202_ACCEPTED
        )


class ResetPasswordView(PublicCustomerView):
    operation = "reset-password"

    @protected_write(request=ResetSerializer, auth=[])
    def post(self, request):
        identity.reset_password(**self.validated(request, ResetSerializer))
        return Response(status=status.HTTP_204_NO_CONTENT)


class RevokeSessionsView(CustomerView):
    @protected_write(sets_cookie=True)
    def post(self, request):
        identity.revoke_sessions(request.user)
        logout(request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)

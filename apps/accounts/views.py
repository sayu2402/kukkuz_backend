from django.contrib.auth import logout
from django.core.exceptions import ValidationError as DjangoValidationError
from django.middleware.csrf import get_token
from drf_spectacular.utils import OpenApiExample, OpenApiParameter, extend_schema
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
    "X-CSRFToken",
    str,
    OpenApiParameter.HEADER,
    required=True,
    description="Copy data.csrf_token from GET /api/v1/auth/csrf/ in this browser. Refresh after login.",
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


def protected_write(
    summary, description, *, request=None, responses=None, auth=None, sets_cookie=False
):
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
    examples = []
    if request is not None:
        examples.append(
            OpenApiExample(
                "Validation error",
                response_only=True,
                status_codes=[400],
                value={
                    "status": False,
                    "status_code": 400,
                    "message": "Validation error.",
                    "data": {},
                    "errors": {"non_field_errors": ["Unexpected request fields."]},
                },
            )
        )
    if responses and 202 in responses:
        examples.append(
            OpenApiExample(
                "Generic acceptance",
                response_only=True,
                status_codes=[202],
                value={
                    "status": True,
                    "status_code": 202,
                    "message": ACCEPTED_MESSAGE,
                    "data": {},
                    "errors": {},
                },
            )
        )
    return extend_schema(
        summary=summary,
        description=description,
        examples=examples,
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
        summary="Get a CSRF token",
        description="Sets the HttpOnly CSRF cookie and returns the masked token in data.csrf_token. Use both on writes.",
        responses={200: CSRF, **COMMON_ERRORS},
        parameters=[CACHE_CONTROL, ALLOW, cookie_header(200)],
        auth=[],
        tags=["customer-auth"],
    )
    def get(self, request):
        return success_response({"csrf_token": get_token(request._request)})


class RegistrationView(PublicCustomerView):
    operation = "register"

    @protected_write(
        "Register a customer",
        "Submits a signup request. Eligible addresses receive a verification email.",
        request=RegistrationSerializer,
        responses={202: ACCEPTED},
        auth=[],
    )
    def post(self, request):
        identity.register(**self.validated(request, RegistrationSerializer))
        return success_response(
            message=ACCEPTED_MESSAGE, status_code=status.HTTP_202_ACCEPTED
        )


class VerificationView(PublicCustomerView):
    operation = "verify"

    @protected_write(
        "Verify a customer email",
        "Confirms the emailed code and the signup password. The code expires and can be used once.",
        request=VerificationSerializer,
        auth=[],
    )
    def post(self, request):
        identity.verify_email(**self.validated(request, VerificationSerializer))
        return Response(status=status.HTTP_204_NO_CONTENT)


class SendVerificationView(PublicCustomerView):
    operation = "resend"

    @protected_write(
        "Resend email verification",
        "Requests a new verification email for an eligible customer, subject to a cooldown.",
        request=EmailSerializer,
        responses={202: ACCEPTED},
        auth=[],
    )
    def post(self, request):
        data = self.validated(request, EmailSerializer)
        identity.send_token(data["email"], CustomerToken.Purpose.VERIFY)
        return success_response(
            message=ACCEPTED_MESSAGE, status_code=status.HTTP_202_ACCEPTED
        )


class LoginView(PublicCustomerView):
    operation = "login"

    @protected_write(
        "Sign in as a customer",
        "Starts a browser session for an eligible verified customer. Fetch a fresh CSRF token after login.",
        request=LoginSerializer,
        auth=[],
        sets_cookie=True,
    )
    def post(self, request):
        identity.start_session(
            request._request, **self.validated(request, LoginSerializer)
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class LogoutView(CustomerView):
    @protected_write(
        "Sign out of the current session",
        "Ends the current customer session and clears the browser session cookie.",
        sets_cookie=True,
    )
    def post(self, request):
        identity.end_session(request._request, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProfileView(CustomerView):
    operation = "profile-update"

    @extend_schema(
        summary="Get the customer profile",
        description="Returns the profile associated with the current authenticated browser session.",
        responses={200: PROFILE, 403: ErrorEnvelope, **COMMON_ERRORS},
        parameters=[CACHE_CONTROL, ALLOW],
        tags=["customer-auth"],
    )
    def get(self, request):
        return success_response(CustomerProfileSerializer(request.user).data)

    @protected_write(
        "Update the customer profile",
        "Updates the signed-in customerâ€™s first or last name.",
        request=ProfileFields,
        responses={200: PROFILE},
    )
    def patch(self, request):
        user = identity.update_profile(
            request.user, self.validated(request, ProfileFields)
        )
        return success_response(CustomerProfileSerializer(user).data)


class ChangePasswordView(CustomerView):
    operation = "change-password"

    @protected_write(
        "Change the customer password",
        "Requires the current password and revokes existing customer sessions after the change.",
        request=ChangePasswordSerializer,
        sets_cookie=True,
    )
    def post(self, request):
        data = self.validated(request, ChangePasswordSerializer)
        identity.change_password(
            request.user, data["current_password"], data["new_password"]
        )
        logout(request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ForgotPasswordView(PublicCustomerView):
    operation = "forgot-password"

    @protected_write(
        "Request password recovery",
        "Sends a recovery email where eligible and returns a generic response.",
        request=EmailSerializer,
        responses={202: ACCEPTED},
        auth=[],
    )
    def post(self, request):
        data = self.validated(request, EmailSerializer)
        identity.send_token(data["email"], CustomerToken.Purpose.RESET)
        return success_response(
            message=ACCEPTED_MESSAGE, status_code=status.HTTP_202_ACCEPTED
        )


class ResetPasswordView(PublicCustomerView):
    operation = "reset-password"

    @protected_write(
        "Reset the customer password",
        "Consumes an unexpired recovery code and revokes existing customer sessions.",
        request=ResetSerializer,
        auth=[],
    )
    def post(self, request):
        identity.reset_password(**self.validated(request, ResetSerializer))
        return Response(status=status.HTTP_204_NO_CONTENT)


class RevokeSessionsView(CustomerView):
    @protected_write(
        "Revoke all customer sessions",
        "Invalidates all sessions for the signed-in customer and signs out the browser.",
        sets_cookie=True,
    )
    def post(self, request):
        identity.revoke_sessions(request.user)
        logout(request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)

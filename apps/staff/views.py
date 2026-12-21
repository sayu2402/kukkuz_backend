from uuid import UUID

from django.conf import settings
from django.middleware.csrf import get_token, rotate_token
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiParameter,
    extend_schema,
    inline_serializer,
)
from rest_framework import serializers
from rest_framework.generics import ListAPIView
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response

from common.api.pagination import BusinessPageNumberPagination
from common.api.responses import success_response
from common.api.schemas import ErrorEnvelope, success_schema
from common.api.views import BusinessAPIView, BusinessResponseMixin

from .authentication import StaffSessionAuthentication
from .models import StaffAuditEvent, StaffIdentity
from .permissions import CanManageStaff, CanReadStaffAudit, IsStaffIdentity
from .serializers import (
    AccessSerializer,
    ConfirmEnrollmentSerializer,
    EnrollmentTokenSerializer,
    ProvisionSerializer,
    RecoverySerializer,
    StaffAuditSerializer,
    StaffLoginSerializer,
    StaffProfileSerializer,
)
from .services import identity
from .services.limits import enforce_limit

CSRF_SCHEMA = success_schema(
    "StaffCsrfResponse",
    inline_serializer("StaffCsrfPayload", {"csrf_token": serializers.CharField()}),
)
ENROLLMENT_SCHEMA = success_schema(
    "StaffEnrollmentResponse",
    inline_serializer("StaffEnrollmentPayload", {"secret": serializers.CharField()}),
)
RECOVERY_SCHEMA = success_schema(
    "StaffRecoveryResponse",
    inline_serializer(
        "StaffRecoveryPayload",
        {"token": serializers.CharField(), "secret": serializers.CharField()},
    ),
)
CONFIRMED_SCHEMA = success_schema(
    "StaffEnrollmentConfirmed",
    inline_serializer(
        "StaffRecoveryCodes",
        {"recovery_codes": serializers.ListField(child=serializers.CharField())},
    ),
)
PROFILE_SCHEMA = success_schema("StaffProfileResponse", StaffProfileSerializer())

CSRF = OpenApiParameter(
    "X-CSRFToken",
    str,
    OpenApiParameter.HEADER,
    required=True,
    description="Use data.csrf_token from GET /api/v1/staff/csrf/ on the same origin. Refresh after login.",
)
CACHE = OpenApiParameter(
    "Cache-Control", str, OpenApiParameter.HEADER, response=True, description="no-store"
)
RETRY = OpenApiParameter("Retry-After", int, OpenApiParameter.HEADER, response=[429])
ALLOW = OpenApiParameter("Allow", str, OpenApiParameter.HEADER, response=True)
COOKIE = OpenApiParameter(
    "Set-Cookie", str, OpenApiParameter.HEADER, response=[200, 204]
)


def documented(
    result,
    *,
    summary,
    description,
    code=200,
    body=None,
    public=False,
    write=False,
    cookies=False,
    limited=False,
    conflict=False,
    target=False,
    forbidden=True,
    pagination=False,
):
    errors = [406, 500]
    if forbidden:
        errors.append(403)
    if body is not None:
        errors.extend([400, 415])
    if target or pagination:
        errors.append(404)
    if conflict:
        errors.append(409)
    if limited:
        errors.extend([429, 503])
    headers = [CACHE, ALLOW]
    if write:
        headers.append(CSRF)
    if limited:
        headers.append(RETRY)
    if cookies:
        headers.append(COOKIE)
    examples = []
    if body is not None:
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
    return extend_schema(
        summary=summary,
        description=description,
        examples=examples,
        request=body,
        responses={code: result, **{status: ErrorEnvelope for status in errors}},
        parameters=headers,
        auth=[] if public else None,
        tags=["staff-access"],
    )


@sensitive_variables()
def validated(request: Request, serializer_class: type[serializers.Serializer]) -> dict:
    enforce_limit("address", request.META.get("REMOTE_ADDR") or "unknown")
    serializer = serializer_class(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    if "token" in data:
        enforce_limit("challenge", data["token"])
    elif "email" in data:
        enforce_limit("identity", data["email"])
    return data


class StaffViewPolicy:
    authentication_classes = [StaffSessionAuthentication]
    parser_classes = [JSONParser]
    permission_classes = [IsStaffIdentity]

    def finalize_response(self, request, response, *args, **kwargs):
        result = super().finalize_response(request, response, *args, **kwargs)
        result["Cache-Control"] = "no-store"
        return result


class StaffView(StaffViewPolicy, BusinessAPIView):
    pass


class PublicStaffView(StaffView):
    permission_classes = [AllowAny]


class CsrfView(PublicStaffView):
    @documented(
        summary="Get a staff CSRF token",
        description="Returns the masked token in data.csrf_token and sets the HttpOnly CSRF cookie. Use both on staff writes.",
        result=CSRF_SCHEMA,
        public=True,
        cookies=True,
        forbidden=False,
    )
    def get(self, request: Request) -> Response:
        return success_response({"csrf_token": get_token(request._request)})


class EnrollmentView(PublicStaffView):
    @documented(
        summary="Load staff enrollment details",
        description="Exchanges an unexpired invitation token for an authenticator setup secret. Keep the secret private.",
        result=ENROLLMENT_SCHEMA,
        body=EnrollmentTokenSerializer,
        public=True,
        write=True,
        limited=True,
    )
    @sensitive_variables()
    def post(self, request: Request) -> Response:
        data = validated(request, EnrollmentTokenSerializer)
        return success_response({"secret": identity.enrollment_details(data["token"])})


class ConfirmEnrollmentView(PublicStaffView):
    @documented(
        summary="Confirm staff MFA enrollment",
        description="Consumes the invitation or recovery challenge after a valid TOTP and password. Save the newly issued recovery codes offline.",
        result=CONFIRMED_SCHEMA,
        body=ConfirmEnrollmentSerializer,
        public=True,
        write=True,
        limited=True,
    )
    @sensitive_variables()
    def post(self, request: Request) -> Response:
        codes = identity.confirm_enrollment(
            **validated(request, ConfirmEnrollmentSerializer)
        )
        return success_response({"recovery_codes": codes})


class RecoveryView(PublicStaffView):
    @documented(
        summary="Start staff MFA recovery",
        description="Requires the current password and an unused recovery code. Revokes existing staff sessions and issues a short-lived enrollment challenge.",
        result=RECOVERY_SCHEMA,
        body=RecoverySerializer,
        public=True,
        write=True,
        limited=True,
    )
    @sensitive_variables()
    def post(self, request: Request) -> Response:
        token, secret = identity.begin_recovery(
            **validated(request, RecoverySerializer)
        )
        return success_response({"token": token, "secret": secret})


@sensitive_variables()
def set_session_cookie(response: Response, value: str, max_age: int) -> None:
    response.set_cookie(
        identity.SESSION_COOKIE,
        value,
        max_age=max_age,
        path=identity.COOKIE_PATH,
        secure=settings.STAFF_SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Strict",
    )


class LoginView(PublicStaffView):
    @documented(
        summary="Sign in as staff",
        description="Requires both a password and a fresh TOTP. Sets the staff session cookie. Fetch a new CSRF token after login.",
        result=None,
        code=204,
        body=StaffLoginSerializer,
        public=True,
        write=True,
        limited=True,
        cookies=True,
    )
    @sensitive_variables()
    def post(self, request: Request) -> Response:
        token = identity.login(
            **validated(request, StaffLoginSerializer),
            prior_token=request.COOKIES.get(identity.SESSION_COOKIE),
        )
        rotate_token(request._request)
        response = Response(status=204)
        set_session_cookie(
            response, token, int(identity.SESSION_LIFETIME.total_seconds())
        )
        return response


class MeView(StaffView):
    @documented(
        summary="Get the signed-in staff profile",
        description="Returns the identity, role and enrollment status associated with the staff session cookie.",
        result=PROFILE_SCHEMA,
    )
    def get(self, request: Request) -> Response:
        return success_response(StaffProfileSerializer(request.user).data)


class LogoutView(StaffView):
    @documented(
        summary="End the current staff session",
        description="Revokes the current staff session and clears its cookie.",
        result=None,
        code=204,
        write=True,
        cookies=True,
    )
    def post(self, request: Request) -> Response:
        identity.close_sessions(request.auth, all_sessions=False)
        response = Response(status=204)
        set_session_cookie(response, "", 0)
        return response


class RevokeView(StaffView):
    @documented(
        summary="Revoke all of your staff sessions",
        description="Revokes all sessions for the signed-in staff identity and clears the browser cookie.",
        result=None,
        code=204,
        write=True,
        cookies=True,
    )
    def post(self, request: Request) -> Response:
        identity.close_sessions(request.auth, all_sessions=True)
        response = Response(status=204)
        set_session_cookie(response, "", 0)
        return response


class StaffPagination(BusinessPageNumberPagination):
    page_size = 25


class DirectoryView(StaffViewPolicy, BusinessResponseMixin, ListAPIView):
    permission_classes = [CanManageStaff]
    pagination_class = StaffPagination
    serializer_class = StaffProfileSerializer
    queryset = StaffIdentity.objects.order_by("email")

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.user.role == StaffIdentity.Role.MANAGER:
            queryset = queryset.filter(role__in=identity.DELEGATED_ROLES)
        return queryset

    @documented(
        summary="List staff identities",
        description="Owners see all staff identities. Staff managers see only operators. Results use the shared page-number envelope.",
        result=StaffProfileSerializer(many=True),
        pagination=True,
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    @documented(
        summary="Invite a staff identity",
        description="Owners can invite any role. Staff managers can invite operators. The enrollment token is delivered by mail.",
        result=PROFILE_SCHEMA,
        code=201,
        body=ProvisionSerializer,
        write=True,
        limited=True,
        conflict=True,
    )
    def post(self, request: Request) -> Response:
        staff = identity.provision(
            request.auth, **validated(request, ProvisionSerializer)
        )
        return success_response(StaffProfileSerializer(staff).data, status_code=201)


class ChangeAccessView(StaffView):
    permission_classes = [CanManageStaff]

    @documented(
        summary="Change a staff identity’s access",
        description="Updates role or enabled status within the caller’s authority and revokes target sessions. The last active owner is protected.",
        result=PROFILE_SCHEMA,
        body=AccessSerializer,
        write=True,
        limited=True,
        conflict=True,
        target=True,
    )
    def patch(self, request: Request, staff_id: UUID) -> Response:
        staff = identity.change_access(
            request.auth, staff_id, **validated(request, AccessSerializer)
        )
        return success_response(StaffProfileSerializer(staff).data)


class ReissueInviteView(StaffView):
    permission_classes = [CanManageStaff]

    @documented(
        summary="Reissue a staff invitation",
        description="Replaces the invitation for an enabled staff identity that has not enrolled.",
        result=None,
        code=204,
        write=True,
        limited=True,
        conflict=True,
        target=True,
    )
    def post(self, request: Request, staff_id: UUID) -> Response:
        enforce_limit("address", request.META.get("REMOTE_ADDR") or "unknown")
        identity.reissue_invite(request.auth, staff_id)
        return Response(status=204)


class AuditView(StaffViewPolicy, BusinessResponseMixin, ListAPIView):
    permission_classes = [CanReadStaffAudit]
    pagination_class = StaffPagination
    serializer_class = StaffAuditSerializer
    queryset = StaffAuditEvent.objects.all()

    @documented(
        summary="List staff security audit events",
        description="Owners and security auditors can read paginated security events. The feed excludes authentication secrets.",
        result=StaffAuditSerializer(many=True),
        pagination=True,
    )
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class RevokeStaffSessionsView(StaffView):
    permission_classes = [CanManageStaff]

    @documented(
        summary="Revoke sessions for a staff identity",
        description="Revokes the target’s sessions within the caller’s role authority. The target’s role and enrollment are retained.",
        result=None,
        code=204,
        write=True,
        target=True,
    )
    def post(self, request: Request, staff_id: UUID) -> Response:
        identity.revoke_staff_sessions(request.auth, staff_id)
        return Response(status=204)

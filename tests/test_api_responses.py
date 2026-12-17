from io import BytesIO
from unittest.mock import patch

from django.db import connection
from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import include, path
from rest_framework.authentication import BasicAuthentication
from rest_framework.exceptions import APIException, Throttled, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.accounts.models import User
from common.api.pagination import BusinessPageNumberPagination
from common.api.responses import error_response, success_response
from common.api.views import BusinessAPIView

PRIVATE = "internal-diagnostic-marker"
EXPECTED_FIELDS = {"status", "status_code", "message", "data", "errors"}


class PublicFixture(BusinessAPIView):
    permission_classes = [AllowAny]


class ResponseFixture(PublicFixture):
    def get(self, request, case):
        if case == "success":
            return Response({"status_code": 999}, status=201)
        if case == "explicit":
            response = error_response(
                422,
                message="Invalid fields.",
                errors={"quantity": ["Choose a positive quantity."]},
                headers={"X-Operation": "explicit"},
            )
            response.set_cookie("fixture", "synthetic")
            return response
        if case == "raw_error":
            return Response({"status_code": 299, "detail": PRIVATE}, status=422)
        if case == "raised":
            raise ValidationError(
                {
                    "non_field_errors": ["Review your input."],
                    "detail": ["A real field."],
                    "items": [{}, {"name": ["Required.", "Use plain text."]}],
                    "a.b": {"value": ["Invalid."]},
                }
            )
        if case == "throttle":
            raise Throttled(wait=9, detail=PRIVATE)
        if case == "handled_500":
            raise APIException(PRIVATE)
        if case == "explicit_500":
            return error_response(502, message=PRIVATE, errors={"detail": [PRIVATE]})
        if case == "unexpected":
            raise RuntimeError(PRIVATE)
        if case == "stream":
            return StreamingHttpResponse([b"one", b"two"], content_type="text/plain")
        if case == "download":
            return FileResponse(
                BytesIO(b"file"), as_attachment=True, filename="fixture.txt"
            )
        return HttpResponse(status=int(case))


class AuthenticationFixture(BusinessAPIView):
    authentication_classes = [BasicAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return success_response()


class PaginationFixture(PublicFixture):
    def get(self, request):
        paginator = BusinessPageNumberPagination()
        paginator.page_size = 2
        rows = paginator.paginate_queryset(["first", "second", "third"], request)
        return paginator.get_paginated_response(rows)


class RollbackFixture(PublicFixture):
    def post(self, request):
        User.objects.create(username="rollback", email="rollback@example.invalid")
        raise ValidationError({"email": ["Rejected."]})


def django_error(request):
    response = HttpResponse(
        PRIVATE, status=403, headers={"Vary": "Cookie", "X-Fixture": "django"}
    )
    response.set_cookie("fixture", "synthetic")
    return response


urlpatterns = [
    path("", include("kukkuz.urls")),
    path("api/v1/test-response/<str:case>/", ResponseFixture.as_view()),
    path("api/v1/test-authenticate/", AuthenticationFixture.as_view()),
    path("api/v1/test-pagination/", PaginationFixture.as_view()),
    path("api/v1/test-rollback/", RollbackFixture.as_view()),
    path("api/v1/test-django/", django_error),
]


class EnvelopeAssertions:
    def assert_envelope(self, response, code, *, success=False, data=None, errors=None):
        self.assertEqual(response.status_code, code)
        body = response.json()
        self.assertEqual(set(body), EXPECTED_FIELDS)
        self.assertIs(body["status"], success)
        self.assertEqual(body["status_code"], code)
        self.assertIsInstance(body["message"], str)
        self.assertTrue(body["message"])
        if data is not None or not success:
            self.assertEqual(body["data"], data if data is not None else {})
        if errors is not None or success:
            self.assertEqual(body["errors"], errors if errors is not None else {})
        return body


@override_settings(ROOT_URLCONF=__name__)
class APIResponseTests(EnvelopeAssertions, SimpleTestCase):
    def get(self, case):
        return self.client.get(f"/api/v1/test-response/{case}/")

    def test_raw_success_uses_the_actual_http_status_and_wraps_only_once(self):
        self.assert_envelope(
            self.get("success"), 201, success=True, data={"status_code": 999}
        )

    def test_explicit_errors_preserve_public_fields_headers_and_cookies(self):
        response = self.get("explicit")
        body = self.assert_envelope(
            response, 422, errors={"quantity": ["Choose a positive quantity."]}
        )
        self.assertEqual(body["message"], "Invalid fields.")
        self.assertEqual(response.headers["X-Operation"], "explicit")
        self.assertIn("fixture", response.cookies)
        raw = self.get("raw_error")
        self.assert_envelope(raw, 422, errors={})
        self.assertNotContains(raw, PRIVATE, status_code=422)

    def test_validation_errors_preserve_non_field_and_nested_fields(self):
        self.assert_envelope(
            self.get("raised"),
            400,
            errors={
                "non_field_errors": ["Review your input."],
                "detail": ["A real field."],
                "items[1].name": ["Required.", "Use plain text."],
                r"a\.b.value": ["Invalid."],
            },
        )

    def test_protocol_headers_survive_exception_handling(self):
        response = self.client.get("/api/v1/test-authenticate/")
        self.assert_envelope(response, 401, errors={})
        self.assertTrue(response.headers["WWW-Authenticate"].startswith("Basic "))
        response = self.get("throttle")
        self.assert_envelope(response, 429, errors={})
        self.assertEqual(response.headers["Retry-After"], "9")
        self.assertNotContains(response, PRIVATE, status_code=429)

    def test_django_response_fallback_preserves_metadata(self):
        response = self.client.get("/api/v1/test-django/")
        self.assert_envelope(response, 403, errors={})
        self.assertEqual(response.headers["Vary"], "Cookie")
        self.assertEqual(response.headers["X-Fixture"], "django")
        self.assertIn("fixture", response.cookies)
        self.assertNotContains(response, PRIVATE, status_code=403)

    def test_django_csrf_failure_is_a_generic_business_api_error(self):
        response = Client(enforce_csrf_checks=True).post("/api/v1/test-django/")
        body = self.assert_envelope(response, 403, errors={})
        self.assertEqual(body["message"], "Access denied.")

    @override_settings(DEBUG=True)
    def test_unexpected_and_explicit_server_errors_are_sanitized(self):
        for case, code in (
            ("handled_500", 500),
            ("explicit_500", 502),
            ("unexpected", 500),
        ):
            with self.subTest(case=case), self.assertLogs("django.request", "ERROR"):
                response = Client(raise_request_exception=False).get(
                    f"/api/v1/test-response/{case}/"
                )
                self.assert_envelope(response, code, errors={})
                self.assertNotContains(response, PRIVATE, status_code=code)
                self.assertNotContains(response, "Traceback", status_code=code)

    def test_unknown_business_route_is_json_and_non_api_route_is_native(self):
        response = self.client.get("/api/v1/absent/")
        self.assert_envelope(response, 404, errors={})
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        response = self.client.get("/absent/")
        self.assertEqual(response.status_code, 404)
        self.assertTrue(response.headers["Content-Type"].startswith("text/html"))

    def test_protocol_and_file_exclusions_keep_their_native_body(self):
        for code in (101, 204, 205, 304):
            with self.subTest(code=code):
                response = self.get(str(code))
                self.assertEqual(response.status_code, code)
                self.assertEqual(response.content, b"")
        response = self.client.head("/api/v1/auth/csrf/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        options = self.client.options("/api/v1/auth/csrf/")
        self.assertEqual(options.status_code, 200)
        self.assertIn("name", options.json())
        self.assertNotIn("status_code", options.json())
        redirect = self.client.get("/api/v1/auth/csrf")
        self.assertEqual(redirect.status_code, 301)
        self.assertEqual(redirect.headers["Location"], "/api/v1/auth/csrf/")
        stream = self.get("stream")
        self.assertEqual(stream.headers["Content-Type"], "text/plain")
        self.assertEqual(b"".join(stream.streaming_content), b"onetwo")
        download = self.get("download")
        self.assertIn("attachment", download.headers["Content-Disposition"])
        self.assertEqual(b"".join(download.streaming_content), b"file")

    def test_pagination_nests_results_and_navigation_under_data(self):
        response = self.client.get("/api/v1/test-pagination/?page=2")
        self.assert_envelope(
            response,
            200,
            success=True,
            data={
                "count": 3,
                "next": None,
                "previous": "http://testserver/api/v1/test-pagination/",
                "results": ["third"],
            },
        )
        self.assert_envelope(
            self.client.get("/api/v1/test-pagination/?page=3"), 404, errors={}
        )

    @override_settings(ROOT_URLCONF="kukkuz.urls")
    def test_native_liveness_and_schema_stay_outside_the_envelope(self):
        live = self.client.get("/api/v1/health/live/")
        self.assertEqual(live.json(), {"status": "live"})
        schema = self.client.get(
            "/api/v1/schema/", HTTP_ACCEPT="application/vnd.oai.openapi+json"
        )
        self.assertEqual(schema.status_code, 200)
        self.assertIn("openapi", schema.json())
        self.assertNotIn("status_code", schema.json())


@override_settings(ROOT_URLCONF=__name__)
class APIRollbackTests(EnvelopeAssertions, TestCase):
    def test_drf_validation_still_rolls_back_an_atomic_request(self):
        with patch.dict(connection.settings_dict, {"ATOMIC_REQUESTS": True}):
            response = self.client.post("/api/v1/test-rollback/")
        self.assert_envelope(response, 400, errors={"email": ["Rejected."]})
        self.assertFalse(User.objects.filter(username="rollback").exists())

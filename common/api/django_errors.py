from collections.abc import Callable

from django.http import HttpRequest, JsonResponse
from django.http.response import HttpResponseBase

from .responses import envelope, error_message, uses_native_response

TECHNICAL_PATHS = {
    "/api/v1/health/live/",
    "/api/v1/health/ready/",
    "/api/v1/schema/",
    "/api/v1/docs/",
}
BODY_HEADERS = {
    "content-digest",
    "content-disposition",
    "content-encoding",
    "content-language",
    "content-length",
    "content-location",
    "content-md5",
    "content-range",
    "content-type",
    "digest",
    "etag",
    "last-modified",
    "repr-digest",
}


class BusinessAPIErrorMiddleware:
    """Normalize Django-level errors after inner middleware and rendering."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        path = request.path_info
        if (
            response.status_code < 400
            or not path.startswith("/api/v1/")
            or path in TECHNICAL_PATHS
            or uses_native_response(request.method, response)
            or getattr(response, "_api_enveloped", False)
        ):
            return response

        replacement = JsonResponse(
            envelope(response.status_code, message=error_message(response.status_code)),
            status=response.status_code,
            headers={
                key: value
                for key, value in response.items()
                if key.lower() not in BODY_HEADERS
            },
        )
        replacement.setdefault("Cache-Control", "no-store")
        replacement.cookies = response.cookies
        replacement._resource_closers.extend(response._resource_closers)
        return replacement

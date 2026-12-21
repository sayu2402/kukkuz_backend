from collections.abc import Mapping, Sequence
from typing import Any

from django.http.response import HttpResponseBase
from rest_framework.response import Response

ERROR_MESSAGES = {
    400: "Bad request.",
    401: "Authentication is required.",
    403: "Access denied.",
    404: "Resource not found.",
    405: "Method not allowed.",
    406: "No acceptable response format.",
    409: "Request conflicts with the current resource state.",
    413: "Request payload is too large.",
    415: "Unsupported media type.",
    429: "Too many requests.",
    503: "Service temporarily unavailable.",
}


def error_message(status_code: int) -> str:
    if status_code >= 500:
        return ERROR_MESSAGES.get(status_code, "An unexpected server error occurred.")
    return ERROR_MESSAGES.get(status_code, "Request failed.")


def envelope(
    status_code: int,
    *,
    message: str,
    data: Any = None,
    errors: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    success = 200 <= status_code < 300
    return {
        "status": success,
        "status_code": status_code,
        "message": message,
        "data": data if success and data is not None else {},
        "errors": dict(errors) if not success and errors else {},
    }


class EnvelopeResponse(Response):
    def __init__(
        self,
        *,
        status_code: int,
        data: Any = None,
        message: str | None = None,
        errors: Mapping[str, Sequence[str]] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(data=data, status=status_code, headers=headers)
        self.public_message = message
        self.public_errors = errors


def success_response(
    data: Any = None,
    *,
    message: str = "Operation successful.",
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
) -> Response:
    if not 200 <= status_code < 300:
        raise ValueError("success_response requires a 2xx status code")
    return EnvelopeResponse(
        data=data, message=message, status_code=status_code, headers=headers
    )


def error_response(
    status_code: int,
    *,
    message: str | None = None,
    errors: Mapping[str, Sequence[str]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """Use only reviewed public messages and field errors."""
    if not 400 <= status_code <= 599:
        raise ValueError("error_response requires a 4xx or 5xx status code")
    return EnvelopeResponse(
        status_code=status_code, message=message, errors=errors, headers=headers
    )


def uses_native_response(method: str, response: HttpResponseBase) -> bool:
    code = response.status_code
    disposition = response.get("Content-Disposition", "").split(";", 1)[0].lower()
    return (
        method == "HEAD"
        or code < 200
        or code in (204, 205)
        or 300 <= code < 400
        or (method == "OPTIONS" and code < 300)
        or (code < 300 and (response.streaming or disposition.strip() == "attachment"))
    )


def finalize_envelope(method: str, response: Response) -> None:
    if uses_native_response(method, response) or getattr(
        response, "_api_enveloped", False
    ):
        return

    code = response.status_code
    message = "Operation successful." if code < 300 else error_message(code)
    errors = None
    if isinstance(response, EnvelopeResponse):
        if code < 500:
            message = response.public_message or message
            errors = response.public_errors

    response.data = envelope(code, message=message, data=response.data, errors=errors)
    response._api_enveloped = True

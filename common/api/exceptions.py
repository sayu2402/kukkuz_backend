from collections.abc import Mapping
from typing import Any

from rest_framework.exceptions import ParseError, ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from .responses import error_response

NON_FIELD_ERRORS = "non_field_errors"


def validation_errors(detail: Any) -> dict[str, list[str]]:
    """Flatten nested fields with dots and list positions with [index]."""
    errors: dict[str, list[str]] = {}

    def append(path: str, message: Any) -> None:
        errors.setdefault(path or NON_FIELD_ERRORS, []).append(str(message))

    def visit(value: Any, path: str = "") -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                segment = "".join(
                    "\\" + char if char in r"\.[]" else char for char in str(key)
                )
                visit(child, f"{path}.{segment}" if path else segment)
        elif isinstance(value, (list, tuple)):
            for index, child in enumerate(value):
                if isinstance(child, (Mapping, list, tuple)):
                    visit(child, f"{path}[{index}]")
                else:
                    append(path, child)
        else:
            append(path, value)

    visit(detail)
    return errors


def exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    # DRF sets rollback flags and computes authentication and retry headers.
    response = drf_exception_handler(exc, context)
    if (
        response is None
        or getattr(context.get("request"), "method", None) == "HEAD"
        or not getattr(context.get("view"), "standardize_api_response", False)
    ):
        return response

    message = None
    errors = None
    if isinstance(exc, ValidationError):
        message = "Validation error."
        errors = validation_errors(exc.detail)
    elif isinstance(exc, ParseError):
        message = "Malformed JSON."

    return error_response(
        response.status_code, message=message, errors=errors, headers=response.headers
    )

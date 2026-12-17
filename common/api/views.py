from typing import Any

from django.http.response import HttpResponseBase
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from .responses import finalize_envelope


class BusinessResponseMixin:
    standardize_api_response = True

    def finalize_response(
        self,
        request: Request,
        response: HttpResponseBase,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponseBase:
        response = super().finalize_response(request, response, *args, **kwargs)
        if isinstance(response, Response):
            finalize_envelope(request.method, response)
        return response


class BusinessAPIView(BusinessResponseMixin, APIView):
    """Base view for JSON business APIs."""

from collections.abc import Sequence
from typing import Any

from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from .responses import success_response
from .schemas import response_schema


class BusinessPageNumberPagination(PageNumberPagination):
    def get_paginated_response(self, data: Sequence[Any]) -> Response:
        return success_response(
            {
                "results": data,
                "count": self.page.paginator.count,
                "next": self.get_next_link(),
                "previous": self.get_previous_link(),
            }
        )

    def get_paginated_response_schema(self, schema: dict[str, Any]) -> dict[str, Any]:
        # drf-spectacular applies this to the list schema.
        return response_schema(
            {
                "type": "object",
                "required": ["results", "count", "next", "previous"],
                "properties": {
                    "results": schema,
                    "count": {"type": "integer", "minimum": 0},
                    "next": {"type": "string", "format": "uri", "nullable": True},
                    "previous": {"type": "string", "format": "uri", "nullable": True},
                },
            }
        )

from typing import Any

from drf_spectacular.utils import extend_schema_field, inline_serializer
from rest_framework import serializers


@extend_schema_field({"type": "object", "additionalProperties": False})
class EmptyObjectField(serializers.DictField):
    pass


def success_schema(
    name: str, data: serializers.BaseSerializer | None = None
) -> serializers.Serializer:
    return inline_serializer(
        name=name,
        fields={
            "status": serializers.BooleanField(),
            "status_code": serializers.IntegerField(),
            "message": serializers.CharField(),
            "data": data if data is not None else EmptyObjectField(),
            "errors": EmptyObjectField(),
        },
    )


ErrorEnvelope = inline_serializer(
    name="ErrorEnvelope",
    fields={
        "status": serializers.BooleanField(),
        "status_code": serializers.IntegerField(),
        "message": serializers.CharField(),
        "data": EmptyObjectField(),
        "errors": serializers.DictField(
            child=serializers.ListField(child=serializers.CharField())
        ),
    },
)


def response_schema(data_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["status", "status_code", "message", "data", "errors"],
        "properties": {
            "status": {"type": "boolean"},
            "status_code": {"type": "integer"},
            "message": {"type": "string"},
            "data": data_schema,
            "errors": {"type": "object", "additionalProperties": False},
        },
    }

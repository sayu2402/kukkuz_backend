from django.conf import settings
from django.db import DatabaseError, connection, transaction
from drf_spectacular.utils import extend_schema, inline_serializer
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

live_response = inline_serializer(
    "Liveness", fields={"status": serializers.ChoiceField(["live"])}
)
ready_response = inline_serializer(
    "Readiness", fields={"status": serializers.ChoiceField(["ready"])}
)
unavailable_response = inline_serializer(
    "Unavailable", fields={"status": serializers.ChoiceField(["unavailable"])}
)


@extend_schema(
    operation_id="getLiveness",
    summary="Check API liveness",
    description="Reports whether the Django API can respond without probing dependencies.",
    tags=["health"],
    responses={200: live_response},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def live(request):
    return Response({"status": "live"}, headers={"Cache-Control": "no-store"})


@extend_schema(
    operation_id="getReadiness",
    summary="Check API readiness",
    description="Returns ready when PostgreSQL and Redis respond, or unavailable with HTTP 503.",
    tags=["health"],
    responses={200: ready_response, 503: unavailable_response},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def ready(request):
    headers = {"Cache-Control": "no-store"}
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL statement_timeout = '1s'")
            cursor.execute("SELECT 1")
            if cursor.fetchone() != (1,):
                raise DatabaseError("Database probe returned an unexpected result")

        with Redis.from_url(
            settings.REDIS_URL,
            socket_connect_timeout=1,
            socket_timeout=1,
            retry=Retry(NoBackoff(), 0),
        ) as redis:
            if not redis.ping():
                raise RedisError("Redis probe returned an unexpected result")
    except DatabaseError, RedisError:
        return Response(
            {"status": "unavailable"},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers=headers,
        )

    return Response({"status": "ready"}, headers=headers)

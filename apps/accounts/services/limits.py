from django.conf import settings
from django.utils.crypto import salted_hmac
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from rest_framework.exceptions import APIException, Throttled

WINDOW_SECONDS = 900
ADDRESS_LIMIT = 60
IDENTITY_LIMIT = 8


class RateLimitUnavailable(APIException):
    status_code = 503
    default_detail = "Authentication is temporarily unavailable."
    default_code = "authentication_unavailable"


def enforce_limit(operation, scope, identifier):
    cap = ADDRESS_LIMIT if scope == "address" else IDENTITY_LIMIT
    fingerprint = salted_hmac(
        "accounts.limit", identifier, algorithm="sha256"
    ).hexdigest()
    key = f"{settings.CUSTOMER_RATE_PREFIX}:{operation}:{scope}:{fingerprint}"
    try:
        with (
            Redis.from_url(
                settings.CUSTOMER_RATE_REDIS_URL,
                socket_connect_timeout=1,
                socket_timeout=1,
                retry=Retry(NoBackoff(), 0),
            ) as redis,
            redis.pipeline() as commands,
        ):
            commands.incr(key)
            commands.expire(key, WINDOW_SECONDS, nx=True)
            commands.ttl(key)
            count, _, ttl = commands.execute()
    except RedisError:
        raise RateLimitUnavailable() from None

    if count > cap:
        raise Throttled(wait=max(ttl, 1))

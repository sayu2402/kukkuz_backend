from django.conf import settings
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from rest_framework.exceptions import Throttled

from .totp import StaffAuthUnavailable


@sensitive_variables()
def enforce_limit(scope: str, identifier: str) -> None:
    fingerprint = salted_hmac(
        "staff.rate-limit", identifier, algorithm="sha256"
    ).hexdigest()
    key = f"{settings.STAFF_RATE_PREFIX}:{scope}:{fingerprint}"
    try:
        with (
            Redis.from_url(
                settings.CUSTOMER_RATE_REDIS_URL,
                socket_connect_timeout=1,
                socket_timeout=1,
                retry=Retry(NoBackoff(), 0),
            ) as client,
            client.pipeline() as pipeline,
        ):
            pipeline.incr(key)
            pipeline.expire(key, 900, nx=True)
            pipeline.ttl(key)
            count, _, ttl = pipeline.execute()
    except RedisError:
        raise StaffAuthUnavailable from None
    if count > (60 if scope == "address" else 12):
        raise Throttled(wait=max(ttl, 1))

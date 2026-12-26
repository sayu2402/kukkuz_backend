from secrets import token_urlsafe

from django.conf import settings
from django.utils.crypto import salted_hmac
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from rest_framework.exceptions import APIException, PermissionDenied, Throttled

GUEST_MARKER = "commerce_guest"


class QuoteThrottleUnavailable(APIException):
    status_code = 503
    default_detail = "Merchandise quote requests are temporarily unavailable."


def buyer_scope(request) -> str | None:
    if request.user.is_authenticated:
        identity = f"customer:{request.user.pk}"
    else:
        if request._request.user.is_authenticated:
            return None
        session = request._request.session
        marker = session.get(GUEST_MARKER)
        if not marker or not session.session_key:
            return None
        identity = f"guest:{session.session_key}:{marker}"
    return salted_hmac("commerce.quote.owner", identity, algorithm="sha256").hexdigest()


def bootstrap(request) -> None:
    if request._request.user.is_authenticated and not request.user.is_authenticated:
        raise PermissionDenied
    session = request._request.session
    if not request.user.is_authenticated and not session.get(GUEST_MARKER):
        session.cycle_key()
        session[GUEST_MARKER] = token_urlsafe(32)


def throttle(
    family: str, scope: str, identity: str, maximum: int, seconds: int
) -> None:
    fingerprint = salted_hmac(
        "commerce.quote.throttle", identity, algorithm="sha256"
    ).hexdigest()
    key = f"{settings.COMMERCE_RATE_PREFIX}:{family}:{scope}:{seconds}:{fingerprint}"
    try:
        with (
            Redis.from_url(
                settings.CUSTOMER_RATE_REDIS_URL,
                socket_connect_timeout=1,
                socket_timeout=1,
                retry=Retry(NoBackoff(), 0),
            ) as client,
            client.pipeline() as commands,
        ):
            commands.incr(key)
            commands.expire(key, seconds, nx=True)
            commands.ttl(key)
            count, _, ttl = commands.execute()
    except RedisError:
        raise QuoteThrottleUnavailable from None
    if count > maximum:
        raise Throttled(wait=max(ttl, 1))

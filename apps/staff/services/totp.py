import base64
import hmac
from uuid import UUID

from django.conf import settings
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import APIException


class StaffAuthUnavailable(APIException):
    status_code = 503


@sensitive_variables()
def enrollment_key() -> bytes:
    value = settings.STAFF_MFA_KEY
    try:
        key = bytes.fromhex(value) if len(value) == 64 else b""
    except ValueError:
        key = b""
    if len(key) != 32:
        raise StaffAuthUnavailable
    return key


def seed(identity: UUID, nonce: UUID) -> bytes:
    return hmac.digest(
        enrollment_key(),
        b"kukkuz/staff/totp/v1:" + identity.bytes + nonce.bytes,
        "sha256",
    )[:20]


def enrollment_secret(identity: UUID, nonce: UUID) -> str:
    return base64.b32encode(seed(identity, nonce)).decode("ascii")


@sensitive_variables()
def hotp(key: bytes, step: int, digits: int = 6) -> str:
    # RFC 4226 dynamic truncation, used by RFC 6238 with a 30-second counter.
    mac = hmac.digest(key, step.to_bytes(8, "big"), "sha1")
    offset = mac[-1] & 0x0F
    value = int.from_bytes(mac[offset : offset + 4], "big") & 0x7FFFFFFF
    return f"{value % (10**digits):0{digits}d}"


@sensitive_variables()
def verify(key: bytes, code: str, last_step: int) -> int | None:
    current = int(timezone.now().timestamp()) // 30
    for step in (current, current - 1, current + 1):
        if step > last_step and hmac.compare_digest(hotp(key, step), code):
            return step
    return None

from datetime import timedelta
from logging import getLogger
from secrets import token_urlsafe
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.db import connection, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables
from rest_framework.exceptions import (
    APIException,
    NotFound,
    PermissionDenied,
    ValidationError,
)

from ..models import (
    Enrollment,
    RecoveryCode,
    StaffAuditEvent,
    StaffIdentity,
    StaffSession,
)
from . import totp

SESSION_LIFETIME = timedelta(hours=8)
INVITE_LIFETIME = timedelta(hours=24)
RECOVERY_LIFETIME = timedelta(minutes=10)
SESSION_COOKIE = "kukkuz_staff_session"
COOKIE_PATH = "/api/v1/staff/"
STAFF_ACCESS_LOCK = 813682017440041347
Role = StaffIdentity.Role
Event = StaffAuditEvent.Event
DELEGATED_ROLES = {Role.OPERATOR}
logger = getLogger(__name__)


class AccessConflict(APIException):
    status_code = 409


@sensitive_variables()
def digest(kind: str, value: str) -> str:
    return salted_hmac(f"staff.{kind}", value, algorithm="sha256").hexdigest()


def _audit(
    event: str,
    *,
    actor: StaffIdentity | None = None,
    subject: StaffIdentity | None = None,
    details: dict | None = None,
) -> None:
    StaffAuditEvent.objects.create(
        event=event, actor=actor, subject=subject, details=details or {}
    )


def _lock_staff_access() -> None:
    # Serialize authorization and owner-quorum changes, including the initial invite.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [STAFF_ACCESS_LOCK])


def _locked_identity(pk: UUID) -> StaffIdentity | None:
    return StaffIdentity.objects.select_for_update().filter(pk=pk).first()


def _active_owners():
    return StaffIdentity.objects.filter(
        role=Role.OWNER, enabled=True, totp_nonce__isnull=False
    )


def lock_active_staff_session(session: StaffSession) -> StaffIdentity:
    """Recheck the MFA session while holding the staff identity lock in a transaction."""
    actor = _locked_identity(session.identity_id)
    if (
        not actor
        or not actor.is_active
        or not StaffSession.objects.filter(
            pk=session.pk, expires_at__gt=timezone.now()
        ).exists()
    ):
        raise PermissionDenied
    return actor


@sensitive_variables()
def _send_invite(email: str, token: str) -> None:
    try:
        delivered = send_mail(
            "Kukkuz staff invitation",
            f"Invitation code: {token}\nUse it within 24 hours on the approved staff enrollment page.",
            settings.DEFAULT_FROM_EMAIL,
            [email],
            fail_silently=True,
        )
    except OSError:
        delivered = 0
    if delivered != 1:
        logger.warning("Staff invitation delivery failed")


@sensitive_variables()
def _invite(identity: StaffIdentity) -> None:
    token = token_urlsafe(32)
    Enrollment.objects.update_or_create(
        identity=identity,
        defaults={
            "purpose": Enrollment.Purpose.INVITE,
            "digest": digest("challenge", token),
            "nonce": uuid4(),
            "expires_at": timezone.now() + INVITE_LIFETIME,
        },
    )
    transaction.on_commit(lambda: _send_invite(identity.email, token))


@transaction.atomic
def bootstrap_owner(email: str) -> None:
    totp.enrollment_key()
    _lock_staff_access()
    if _active_owners().exists() or StaffIdentity.objects.exclude(email=email).exists():
        raise AccessConflict("Staff bootstrap is closed.")
    identity, created = StaffIdentity.objects.get_or_create(
        email=email, defaults={"role": Role.OWNER}
    )
    if identity.role != Role.OWNER or identity.totp_nonce or not identity.enabled:
        raise AccessConflict("Staff bootstrap is closed.")
    _invite(identity)
    _audit(Event.INVITED if created else Event.INVITE_REISSUED, subject=identity)


def can_manage(actor: StaffIdentity, role: str) -> bool:
    return actor.role == Role.OWNER or (
        actor.role == Role.MANAGER and role in DELEGATED_ROLES
    )


@transaction.atomic
def provision(session: StaffSession, email: str, role: str) -> StaffIdentity:
    totp.enrollment_key()
    _lock_staff_access()
    actor = lock_active_staff_session(session)
    if not can_manage(actor, role):
        raise PermissionDenied
    if StaffIdentity.objects.filter(email=email).exists():
        raise AccessConflict("A staff identity with that address already exists.")
    identity = StaffIdentity.objects.create(email=email, role=role)
    _invite(identity)
    _audit(Event.INVITED, actor=actor, subject=identity, details={"role": role})
    return identity


@transaction.atomic
def reissue_invite(session: StaffSession, identity_id: UUID) -> None:
    totp.enrollment_key()
    _lock_staff_access()
    actor = lock_active_staff_session(session)
    target = _locked_identity(identity_id)
    if target is None:
        raise NotFound
    if not can_manage(actor, target.role):
        raise PermissionDenied
    if target.totp_nonce or not target.enabled:
        raise AccessConflict("An enabled, unenrolled staff identity is required.")
    _invite(target)
    _audit(Event.INVITE_REISSUED, actor=actor, subject=target)


@transaction.atomic
def change_access(
    session: StaffSession,
    identity_id: UUID,
    *,
    role: str | None = None,
    enabled: bool | None = None,
) -> StaffIdentity:
    _lock_staff_access()
    actor = lock_active_staff_session(session)
    target = _locked_identity(identity_id)
    if target is None:
        raise NotFound
    new_role = target.role if role is None else role
    new_enabled = target.enabled if enabled is None else enabled
    if not can_manage(actor, target.role) or not can_manage(actor, new_role):
        raise PermissionDenied
    if (target.role, target.enabled) == (new_role, new_enabled):
        return target
    if (
        target.role == Role.OWNER
        and target.is_active
        and (new_role != Role.OWNER or not new_enabled)
        and not _active_owners().exclude(pk=target.pk).exists()
    ):
        raise AccessConflict("At least one enrolled owner must remain active.")
    details = {
        "previous_role": target.role,
        "role": new_role,
        "previous_enabled": target.enabled,
        "enabled": new_enabled,
    }
    target.role = new_role
    target.enabled = new_enabled
    target.save(update_fields=["role", "enabled"])
    StaffSession.objects.filter(identity=target).delete()
    # A challenge created under earlier access must not activate after access changes.
    Enrollment.objects.filter(identity=target).delete()
    _audit(Event.ACCESS_CHANGED, actor=actor, subject=target, details=details)
    return target


@sensitive_variables()
def _challenge(token: str, *, lock: bool = False) -> Enrollment:
    lookup = Enrollment.objects.filter(digest=digest("challenge", token))
    if lock:
        identity_id = lookup.values_list("identity_id", flat=True).first()
        if identity_id is None or _locked_identity(identity_id) is None:
            raise PermissionDenied
    item = (
        lookup.select_related("identity")
        .filter(identity__enabled=True, expires_at__gt=timezone.now())
        .first()
    )
    if item is None:
        raise PermissionDenied
    return item


@sensitive_variables()
def enrollment_details(token: str) -> str:
    item = _challenge(token)
    if item.purpose != Enrollment.Purpose.INVITE:
        raise PermissionDenied
    return totp.enrollment_secret(item.identity_id, item.nonce)


@transaction.atomic
@sensitive_variables()
def confirm_enrollment(token: str, password: str, code: str) -> list[str]:
    # Initial owner activation and owner management must agree on the same quorum.
    _lock_staff_access()
    item = _challenge(token, lock=True)
    identity = item.identity
    recovering = item.purpose == Enrollment.Purpose.RECOVER
    if recovering and not check_password(password, identity.password_hash):
        raise PermissionDenied
    step = totp.verify(totp.seed(identity.pk, item.nonce), code, -1)
    if step is None:
        raise PermissionDenied
    if not recovering:
        try:
            validate_password(password, user=identity)
        except DjangoValidationError as exc:
            raise ValidationError({"password": exc.messages}) from None
        identity.password_hash = make_password(password)
    identity.totp_nonce = item.nonce
    identity.last_totp_step = step
    identity.save(update_fields=["password_hash", "totp_nonce", "last_totp_step"])
    item.delete()
    StaffSession.objects.filter(identity=identity).delete()
    RecoveryCode.objects.filter(identity=identity).delete()
    codes = [token_urlsafe(20) for _ in range(8)]
    RecoveryCode.objects.bulk_create(
        [
            RecoveryCode(identity=identity, digest=digest("recovery-code", value))
            for value in codes
        ]
    )
    _audit(
        Event.RECOVERED if recovering else Event.ENROLLED,
        actor=identity,
        subject=identity,
    )
    return codes


@sensitive_variables()
def _locked_login_candidate(email: str, password: str) -> StaffIdentity | None:
    identity = StaffIdentity.objects.select_for_update().filter(email=email).first()
    verified = check_password(password, identity.password_hash if identity else "!")
    if verified and identity and identity.is_active:
        return identity
    return None


@sensitive_variables()
def login(email: str, password: str, code: str, prior_token: str | None) -> str:
    totp.enrollment_key()
    with transaction.atomic():
        identity = _locked_login_candidate(email, password)
        step = (
            totp.verify(
                totp.seed(identity.pk, identity.totp_nonce),
                code,
                identity.last_totp_step,
            )
            if identity
            else None
        )
        if step is not None:
            identity.last_totp_step = step
            identity.save(update_fields=["last_totp_step"])
            if prior_token:
                StaffSession.objects.filter(
                    identity=identity, digest=digest("session", prior_token)
                ).delete()
            token = token_urlsafe(32)
            StaffSession.objects.create(
                identity=identity,
                digest=digest("session", token),
                expires_at=timezone.now() + SESSION_LIFETIME,
            )
            _audit(Event.LOGIN, actor=identity, subject=identity)
            return token
        _audit(Event.LOGIN_DENIED)
    raise PermissionDenied


@sensitive_variables()
def begin_recovery(email: str, password: str, recovery_code: str) -> tuple[str, str]:
    totp.enrollment_key()
    with transaction.atomic():
        identity = _locked_login_candidate(email, password)
        if (
            identity
            and RecoveryCode.objects.filter(
                identity=identity, digest=digest("recovery-code", recovery_code)
            ).delete()[0]
        ):
            token = token_urlsafe(32)
            item, _ = Enrollment.objects.update_or_create(
                identity=identity,
                defaults={
                    "purpose": Enrollment.Purpose.RECOVER,
                    "digest": digest("challenge", token),
                    "nonce": uuid4(),
                    "expires_at": timezone.now() + RECOVERY_LIFETIME,
                },
            )
            StaffSession.objects.filter(identity=identity).delete()
            _audit(Event.RECOVERY_STARTED, actor=identity, subject=identity)
            return token, totp.enrollment_secret(identity.pk, item.nonce)
        _audit(Event.RECOVERY_DENIED)
    raise PermissionDenied


@transaction.atomic
def close_sessions(session: StaffSession, *, all_sessions: bool) -> None:
    actor = lock_active_staff_session(session)
    sessions = StaffSession.objects.filter(identity=actor)
    if not all_sessions:
        sessions = sessions.filter(pk=session.pk)
    sessions.delete()
    _audit(Event.REVOKED if all_sessions else Event.LOGOUT, actor=actor, subject=actor)


@transaction.atomic
def revoke_staff_sessions(session: StaffSession, identity_id: UUID) -> None:
    _lock_staff_access()
    actor = lock_active_staff_session(session)
    target = _locked_identity(identity_id)
    if target is None:
        raise NotFound
    if not can_manage(actor, target.role):
        raise PermissionDenied
    StaffSession.objects.filter(identity=target).delete()
    _audit(Event.REVOKED, actor=actor, subject=target)

from datetime import timedelta
from functools import partial
from logging import getLogger
from secrets import token_urlsafe
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.crypto import salted_hmac

from ..models import AuthenticationEvent, CustomerToken, User

SESSION_GENERATION_KEY = "accounts.customer_generation"
TOKEN_TTL = {
    CustomerToken.Purpose.VERIFY: timedelta(hours=24),
    CustomerToken.Purpose.RESET: timedelta(minutes=30),
}
logger = getLogger(__name__)


class InvalidCredentials(Exception):
    pass


class InvalidToken(Exception):
    pass


def is_customer(user, *, verified=True):
    return (
        user.is_authenticated
        and user.is_active
        and not user.is_staff
        and not user.is_superuser
        and user.has_usable_password()
        and (not verified or user.email_verified_at is not None)
    )


def record(event, user=None):
    AuthenticationEvent.objects.create(event=event, user=user)


def _token_digest(token):
    return salted_hmac("accounts.customer-token", token, algorithm="sha256").hexdigest()


def _by_email(email):
    return User.objects.alias(email_identity=Lower("email")).filter(
        email_identity=email
    )


def _deliver(purpose, email, token):
    subject = (
        "Verify your Kukkuz email"
        if purpose == CustomerToken.Purpose.VERIFY
        else "Reset your Kukkuz password"
    )
    try:
        sent = send_mail(
            subject,
            f"Your code: {token}\n",
            settings.DEFAULT_FROM_EMAIL,
            [email],
            fail_silently=True,
        )
    except OSError:
        sent = 0
    if sent != 1:
        logger.warning("Customer authentication email delivery failed")


def _issue(user, purpose):
    # Callers hold the user lock, or just inserted this user in their transaction.
    token = token_urlsafe(32)
    CustomerToken.objects.update_or_create(
        user=user,
        purpose=purpose,
        defaults={
            "digest": _token_digest(token),
            "expires_at": timezone.now() + TOKEN_TTL[purpose],
            "used_at": None,
        },
    )
    transaction.on_commit(partial(_deliver, purpose, user.email, token))


def register(*, email, password, **profile):
    candidate = User(email=email, username=uuid4().hex, **profile)
    candidate.set_password(password)
    try:
        with transaction.atomic():
            candidate.save(force_insert=True)
            _issue(candidate, CustomerToken.Purpose.VERIFY)
            record(AuthenticationEvent.Kind.REGISTERED, candidate)
    except IntegrityError as error:
        driver_error = error.__cause__
        if (
            getattr(getattr(driver_error, "diag", None), "constraint_name", None)
            != "accounts_email_ci_unique"
        ):
            raise


@transaction.atomic
def send_token(email, purpose):
    user = _by_email(email).select_for_update().first()
    if not user or not is_customer(user, verified=False):
        return
    if purpose == CustomerToken.Purpose.VERIFY and user.email_verified_at:
        return

    delivery_token = CustomerToken.objects.filter(
        user=user, purpose=purpose, used_at__isnull=True
    ).first()
    if delivery_token and delivery_token.expires_at - timezone.now() > TOKEN_TTL[
        purpose
    ] - timedelta(seconds=60):
        return

    _issue(user, purpose)
    event = (
        AuthenticationEvent.Kind.VERIFICATION_SENT
        if purpose == CustomerToken.Purpose.VERIFY
        else AuthenticationEvent.Kind.RECOVERY_SENT
    )
    record(event, user)


def _lock_token(token, purpose):
    digest = _token_digest(token)
    tokens = CustomerToken.objects.filter(
        purpose=purpose, digest=digest, used_at__isnull=True
    )
    user_id = tokens.values_list("user_id", flat=True).first()
    if user_id is None:
        raise InvalidToken
    user = User.objects.select_for_update().filter(pk=user_id).first()
    if not user or not is_customer(user, verified=False):
        raise InvalidToken
    item = tokens.filter(user=user, expires_at__gt=timezone.now()).first()
    if item is None:
        raise InvalidToken
    return user, item


def _consume(item):
    item.used_at = timezone.now()
    item.save(update_fields=["used_at"])


@transaction.atomic
def verify_email(token, password):
    user, item = _lock_token(token, CustomerToken.Purpose.VERIFY)
    if user.email_verified_at or not check_password(password, user.password):
        raise InvalidToken
    user.email_verified_at = timezone.now()
    user.save(update_fields=["email_verified_at"])
    _consume(item)
    record(AuthenticationEvent.Kind.VERIFIED, user)


def start_session(request, email, password):
    user = _by_email(email).first()
    if user is None:
        make_password(password)
        valid = False
    else:
        valid = check_password(password, user.password)
    if not valid or not is_customer(user):
        record(AuthenticationEvent.Kind.LOGIN_REJECTED)
        raise InvalidCredentials

    # Rotate even if the same customer signs in again with an existing session.
    previous_key = request.session.session_key
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    if previous_key and request.session.session_key == previous_key:
        request.session.cycle_key()
    request.session.set_expiry(
        timezone.now() + timedelta(seconds=settings.SESSION_COOKIE_AGE)
    )
    request.session[SESSION_GENERATION_KEY] = user.session_generation
    record(AuthenticationEvent.Kind.LOGIN, user)


def end_session(request, user):
    logout(request)
    record(AuthenticationEvent.Kind.LOGOUT, user)


def _lock_customer(current_user):
    user = User.objects.select_for_update().filter(pk=current_user.pk).first()
    if (
        not user
        or not is_customer(user)
        or user.session_generation != current_user.session_generation
    ):
        raise InvalidCredentials
    return user


@transaction.atomic
def update_profile(current_user, profile):
    user = _lock_customer(current_user)
    for field, value in profile.items():
        setattr(user, field, value)
    if profile:
        user.save(update_fields=[*profile, "profile_updated_at"])
    return user


def _replace_password(user, password):
    validate_password(password, user)
    user.set_password(password)
    user.session_generation += 1
    user.save(update_fields=["password", "session_generation"])
    CustomerToken.objects.filter(user=user, used_at__isnull=True).update(
        used_at=timezone.now()
    )


@transaction.atomic
def change_password(current_user, password, new_password):
    user = _lock_customer(current_user)
    if not check_password(password, user.password):
        raise InvalidCredentials
    _replace_password(user, new_password)
    record(AuthenticationEvent.Kind.PASSWORD_CHANGED, user)


@transaction.atomic
def reset_password(token, new_password):
    user, _ = _lock_token(token, CustomerToken.Purpose.RESET)
    _replace_password(user, new_password)
    if not user.email_verified_at:
        _issue(user, CustomerToken.Purpose.VERIFY)
    record(AuthenticationEvent.Kind.PASSWORD_RESET, user)


@transaction.atomic
def revoke_sessions(current_user):
    user = _lock_customer(current_user)
    user.session_generation += 1
    user.save(update_fields=["session_generation"])
    record(AuthenticationEvent.Kind.SESSIONS_REVOKED, user)

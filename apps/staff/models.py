import uuid

from django.db import models
from django.db.models.functions import Lower, Trim


class StaffIdentity(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        MANAGER = "manager", "Staff manager"
        OPERATOR = "operator", "Operator"
        AUDITOR = "auditor", "Security auditor"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(max_length=254, unique=True)
    role = models.CharField(max_length=8, choices=Role.choices)
    password_hash = models.CharField(max_length=128, editable=False, blank=True)
    enabled = models.BooleanField(default=True)
    totp_nonce = models.UUIDField(null=True, editable=False)
    last_totp_step = models.BigIntegerField(default=-1, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(email="") & models.Q(email=Lower(Trim("email"))),
                name="staff_email_required_canonical",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    role__in=["owner", "manager", "operator", "auditor"]
                ),
                name="staff_role_valid",
            ),
        ]

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def is_active(self) -> bool:
        return self.enabled and self.totp_nonce is not None


STAFF_ROLE_CHOICES = StaffIdentity.Role.choices


class StaffSession(models.Model):
    identity = models.ForeignKey(StaffIdentity, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField(db_index=True)


class Enrollment(models.Model):
    class Purpose(models.TextChoices):
        INVITE = "invite", "Invitation"
        RECOVER = "recover", "MFA recovery"

    identity = models.OneToOneField(StaffIdentity, on_delete=models.CASCADE)
    purpose = models.CharField(max_length=7, choices=Purpose.choices)
    digest = models.CharField(max_length=64, unique=True, editable=False)
    nonce = models.UUIDField(default=uuid.uuid4, editable=False)
    expires_at = models.DateTimeField()


class RecoveryCode(models.Model):
    identity = models.ForeignKey(StaffIdentity, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64, unique=True, editable=False)


class StaffAuditEvent(models.Model):
    class Event(models.TextChoices):
        INVITED = "invited", "Staff invited"
        ENROLLED = "enrolled", "MFA enrolled"
        RECOVERY_STARTED = "recovery_started", "MFA recovery started"
        RECOVERED = "recovered", "MFA recovered"
        LOGIN = "login", "Staff login"
        LOGIN_DENIED = "login_denied", "Staff login rejected"
        RECOVERY_DENIED = "recovery_denied", "Staff recovery rejected"
        LOGOUT = "logout", "Staff logout"
        REVOKED = "revoked", "Staff sessions revoked"
        ACCESS_CHANGED = "access_changed", "Staff role or access changed"
        INVITE_REISSUED = "invite_reissued", "Staff invitation reissued"

    actor = models.ForeignKey(
        StaffIdentity, null=True, on_delete=models.PROTECT, related_name="+"
    )
    subject = models.ForeignKey(
        StaffIdentity, null=True, on_delete=models.PROTECT, related_name="+"
    )
    event = models.CharField(max_length=24, choices=Event.choices)
    occurred_at = models.DateTimeField(auto_now_add=True)
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-id"]

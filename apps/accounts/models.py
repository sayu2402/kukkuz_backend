from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models.functions import Lower, Trim


def canonical_email(email):
    return email.strip().lower()


class User(AbstractUser):
    email = models.EmailField(max_length=254)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    profile_updated_at = models.DateTimeField(auto_now=True, null=True)
    session_generation = models.PositiveBigIntegerField(default=0)

    class Meta:
        verbose_name = "user"
        verbose_name_plural = "users"
        constraints = [
            models.UniqueConstraint(Lower("email"), name="accounts_email_ci_unique"),
            models.CheckConstraint(
                condition=~models.Q(email="") & models.Q(email=Lower(Trim("email"))),
                name="accounts_email_required_canonical",
            ),
        ]

    def save(self, *args, **kwargs):
        self.email = canonical_email(self.email)
        return super().save(*args, **kwargs)


class CustomerToken(models.Model):
    class Purpose(models.TextChoices):
        VERIFY = "verify", "Email verification"
        RESET = "reset", "Password reset"

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    purpose = models.CharField(max_length=6, choices=Purpose.choices)
    digest = models.CharField(max_length=64, unique=True, editable=False)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "purpose"], name="accounts_one_token_per_purpose"
            )
        ]


class AuthenticationEvent(models.Model):
    class Kind(models.TextChoices):
        REGISTERED = "registered"
        VERIFIED = "verified"
        VERIFICATION_SENT = "verification_sent"
        LOGIN = "login"
        LOGIN_REJECTED = "login_rejected"
        LOGOUT = "logout"
        RECOVERY_SENT = "recovery_sent"
        PASSWORD_CHANGED = "password_changed"
        PASSWORD_RESET = "password_reset"
        SESSIONS_REVOKED = "sessions_revoked"

    user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    event = models.CharField(max_length=24, choices=Kind.choices)
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)

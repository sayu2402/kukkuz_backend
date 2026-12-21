from django.views.decorators.debug import sensitive_variables
from rest_framework import serializers

from .models import StaffAuditEvent, StaffIdentity


class StaffInputSerializer(serializers.Serializer):
    @sensitive_variables()
    def to_internal_value(self, data):
        if isinstance(data, dict) and data.keys() - self.fields.keys():
            raise serializers.ValidationError(
                {"non_field_errors": ["Unexpected request fields."]}
            )
        return super().to_internal_value(data)


class StaffEmailSerializer(StaffInputSerializer):
    email = serializers.EmailField(max_length=254)

    def validate_email(self, email: str) -> str:
        if not email.isascii():
            raise serializers.ValidationError("Enter an ASCII email address.")
        return email.lower()


class ProvisionSerializer(StaffEmailSerializer):
    role = serializers.ChoiceField(choices=StaffIdentity.Role.choices)


class AccessSerializer(StaffInputSerializer):
    role = serializers.ChoiceField(choices=StaffIdentity.Role.choices, required=False)
    enabled = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Provide a role or enabled value.")
        return attrs


class EnrollmentTokenSerializer(StaffInputSerializer):
    token = serializers.RegexField(
        r"^[a-zA-Z0-9_-]{43}\Z", trim_whitespace=False, write_only=True
    )


class StaffLoginSerializer(StaffEmailSerializer):
    password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )
    code = serializers.RegexField(
        r"^[0-9]{6}\Z", trim_whitespace=False, write_only=True
    )


class ConfirmEnrollmentSerializer(EnrollmentTokenSerializer):
    password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )
    code = serializers.RegexField(
        r"^[0-9]{6}\Z", trim_whitespace=False, write_only=True
    )


class RecoverySerializer(StaffEmailSerializer):
    password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )
    recovery_code = serializers.RegexField(
        r"^[a-zA-Z0-9_-]{27}\Z", trim_whitespace=False, write_only=True
    )


class StaffProfileSerializer(serializers.ModelSerializer):
    enrolled = serializers.SerializerMethodField()

    class Meta:
        model = StaffIdentity
        fields = ("id", "email", "role", "enabled", "enrolled")
        read_only_fields = fields

    def get_enrolled(self, identity: StaffIdentity) -> bool:
        return identity.totp_nonce is not None


class AuditDetailsSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=StaffIdentity.Role.choices, required=False)
    previous_role = serializers.ChoiceField(
        choices=StaffIdentity.Role.choices, required=False
    )
    enabled = serializers.BooleanField(required=False)
    previous_enabled = serializers.BooleanField(required=False)


class StaffAuditSerializer(serializers.ModelSerializer):
    actor = serializers.UUIDField(source="actor_id", allow_null=True, read_only=True)
    subject = serializers.UUIDField(
        source="subject_id", allow_null=True, read_only=True
    )
    details = AuditDetailsSerializer(read_only=True)

    class Meta:
        model = StaffAuditEvent
        fields = ("id", "actor", "subject", "event", "occurred_at", "details")
        read_only_fields = fields

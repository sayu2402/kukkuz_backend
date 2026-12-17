from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from rest_framework import serializers

from .models import User, canonical_email


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict) and data.keys() - self.fields.keys():
            raise serializers.ValidationError(
                {"non_field_errors": ["Unexpected request fields."]}
            )
        return super().to_internal_value(data)


class EmailSerializer(StrictSerializer):
    email = serializers.EmailField(max_length=254)

    def validate_email(self, email):
        if not email.isascii():
            raise serializers.ValidationError("Enter an ASCII email address.")
        return canonical_email(email)


class ProfileFields(StrictSerializer):
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)


class LoginSerializer(EmailSerializer):
    password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )


class RegistrationSerializer(LoginSerializer, ProfileFields):
    def validate(self, attrs):
        try:
            validate_password(
                attrs["password"],
                User(
                    email=attrs["email"],
                    first_name=attrs.get("first_name", ""),
                    last_name=attrs.get("last_name", ""),
                ),
            )
        except ValidationError as error:
            raise serializers.ValidationError({"password": error.messages}) from None
        return attrs


class TokenSerializer(StrictSerializer):
    token = serializers.RegexField(
        r"^[a-zA-Z0-9_-]{43}\Z", write_only=True, trim_whitespace=False
    )


class VerificationSerializer(TokenSerializer):
    password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )


class ResetSerializer(TokenSerializer):
    new_password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )


class ChangePasswordSerializer(StrictSerializer):
    current_password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )
    new_password = serializers.CharField(
        max_length=128, trim_whitespace=False, write_only=True
    )


class CustomerProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = (
            "email",
            "first_name",
            "last_name",
            "date_joined",
            "email_verified_at",
            "profile_updated_at",
        )
        read_only_fields = fields


class CsrfSerializer(serializers.Serializer):
    csrf_token = serializers.CharField()

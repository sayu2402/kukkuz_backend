from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from drf_spectacular.utils import OpenApiParameter
from rest_framework import serializers as s

from . import models as m
from .services import eligible

MAX_UNITS = 2**53 - 1
IDEMPOTENCY = OpenApiParameter(
    "Idempotency-Key", str, OpenApiParameter.HEADER, required=True
)


def idempotency_key(request):
    key = request.headers.get("Idempotency-Key", "").strip()
    if (
        not key
        or len(key) > 100
        or any(not 33 <= ord(character) <= 126 for character in key)
    ):
        raise s.ValidationError(
            {"Idempotency-Key": "Supply a visible ASCII key of 1 to 100 characters."}
        )
    return key


class Input(s.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict) and data.keys() - self.fields.keys():
            raise s.ValidationError(
                {"non_field_errors": ["Unexpected request fields."]}
            )
        return super().to_internal_value(data)


class Reason(Input):
    reason = s.CharField(max_length=250)


class LocationFields(Reason):
    name = s.CharField(max_length=120, required=False)
    timezone = s.CharField(max_length=64, required=False)
    storage_policy_reference = s.CharField(
        max_length=180, required=False, allow_blank=True
    )

    def validate_timezone(self, value):
        try:
            ZoneInfo(value)
        except ValueError, ZoneInfoNotFoundError:
            raise s.ValidationError("Use a recognized IANA time zone.") from None
        return value


class CreateLocation(LocationFields):
    code = s.SlugField(max_length=40)
    name = s.CharField(max_length=120)
    timezone = s.CharField(max_length=64)


class LocationRevision(Reason):
    location_id = s.UUIDField()
    expected_revision = s.IntegerField(min_value=1)


class ChangeLocation(LocationFields, LocationRevision):
    active = s.BooleanField(required=False)

    def validate(self, attrs):
        if (
            not {"name", "timezone", "storage_policy_reference", "active"}
            & attrs.keys()
        ):
            raise s.ValidationError("Supply at least one editable field.")
        return attrs


class ChangeGrant(LocationRevision):
    staff_id = s.UUIDField()
    granted = s.BooleanField()


class Provenance(Reason):
    location_id = s.UUIDField()
    label_id = s.UUIDField(required=False, allow_null=True)
    manufactured_on = s.DateField(required=False)
    packed_on = s.DateField(required=False)
    marked_date = s.RegexField(r"^\d{4}-\d{2}(?:-\d{2})?$", required=False)
    date_kind = s.ChoiceField(
        choices=["expiry", "use_by", "best_before"], required=False
    )
    expiry_at = s.DateTimeField(required=False)
    date_policy_reference = s.CharField(max_length=180, required=False)
    provenance_reference = s.CharField(max_length=300, required=False)

    def validate(self, attrs):
        if bool(attrs.get("marked_date")) != bool(attrs.get("date_kind")):
            raise s.ValidationError(
                "Provide the actual date mark and its type together."
            )
        value = attrs.get("marked_date")
        if value:
            try:
                date.fromisoformat(value + "-01" if len(value) == 7 else value)
            except ValueError:
                raise s.ValidationError(
                    {"marked_date": "Provide a valid calendar month or date."}
                ) from None
        return attrs


class CreateBatch(Provenance):
    variant_id = s.UUIDField()
    source_key = s.CharField(max_length=100)
    original_lot_code = s.CharField(max_length=100, trim_whitespace=False)
    synthetic = s.BooleanField(default=False)

    def validate_original_lot_code(self, value):
        if not value.strip() or any(ord(character) < 32 for character in value):
            raise s.ValidationError(
                "Provide a nonempty lot code without control characters."
            )
        return value


class VerifyBatch(Provenance):
    batch_id = s.UUIDField()
    expected_revision = s.IntegerField(min_value=1)


class BatchCommand(Reason):
    batch_id = s.UUIDField()
    location_id = s.UUIDField()
    expected_revision = s.IntegerField(min_value=1)


class ReceiptCommand(BatchCommand):
    source_document = s.CharField(max_length=150)
    source_line = s.CharField(max_length=60)
    quantity = s.IntegerField(min_value=1, max_value=MAX_UNITS)


class IncreaseCommand(ReceiptCommand):
    correction_of_id = s.UUIDField(required=False)


class BalanceCommand(BatchCommand):
    receipt_id = s.UUIDField()
    expected_balance_revision = s.IntegerField(min_value=1)
    quantity = s.IntegerField(min_value=1, max_value=MAX_UNITS)


class TransferCommand(BalanceCommand):
    destination_id = s.UUIDField()

    def validate(self, attrs):
        if attrs["destination_id"] == attrs["location_id"]:
            raise s.ValidationError({"destination_id": "Use a different destination."})
        return attrs


class RemovalCommand(BalanceCommand):
    from_hold = s.BooleanField(default=False)
    correction_of_id = s.UUIDField(required=False)


class BatchReleaseCommand(BatchCommand):
    evidence_reference = s.CharField(max_length=300)
    policy_reference = s.CharField(max_length=180)


class HoldReleaseCommand(BatchReleaseCommand, BalanceCommand):
    pass


class InventoryQuery(Input):
    page = s.IntegerField(min_value=1, required=False)
    location_id = s.UUIDField(required=False)
    batch_id = s.UUIDField(required=False)
    variant_id = s.UUIDField(required=False)


class ReconcileQuery(Input):
    page = s.IntegerField(min_value=1, required=False)
    location_id = s.UUIDField()


class ReconciliationRow(s.Serializer):
    balance_id = s.IntegerField()
    receipt_id = s.UUIDField()
    physical = s.IntegerField()
    held = s.IntegerField()
    ledger_physical = s.IntegerField()
    ledger_held = s.IntegerField()
    reserved = s.IntegerField()
    ledger_reserved = s.IntegerField()
    allocated_reserved = s.IntegerField()
    revision = s.IntegerField()
    entries = s.IntegerField()
    ledger_consistent = s.BooleanField()


class LocationData(s.ModelSerializer):
    class Meta:
        model = m.Location
        fields = ("id", "code", "name", "timezone", "active", "revision")


class GrantData(s.ModelSerializer):
    class Meta:
        model = m.LocationGrant
        fields = ("id", "location_id", "staff_id")


class BatchData(s.ModelSerializer):
    class Meta:
        model = m.Batch
        fields = (
            "id",
            "variant_id",
            "label_id",
            "source_key",
            "original_lot_code",
            "manufactured_on",
            "packed_on",
            "marked_date",
            "date_kind",
            "expiry_at",
            "synthetic",
            "quarantined",
            "revision",
            "created_at",
        )


class ReceiptData(s.ModelSerializer):
    class Meta:
        model = m.Receipt
        fields = (
            "id",
            "location_id",
            "batch_id",
            "source_document",
            "source_line",
            "quantity",
            "created_at",
        )


class BalanceData(s.ModelSerializer):
    batch_id = s.UUIDField(source="receipt.batch_id")
    available = s.SerializerMethodField()

    class Meta:
        model = m.Balance
        fields = (
            "id",
            "receipt_id",
            "batch_id",
            "location_id",
            "physical",
            "held",
            "reserved",
            "available",
            "revision",
        )

    def get_available(self, row: m.Balance) -> int:
        return row.physical - row.held - row.reserved if eligible(row) else 0


class OperationData(s.ModelSerializer):
    class Meta:
        model = m.Operation
        fields = (
            "id",
            "kind",
            "batch_id",
            "location_id",
            "destination_id",
            "receipt_id",
            "correction_of_id",
            "quantity",
            "created_at",
        )


class AuditData(OperationData):
    class Meta(OperationData.Meta):
        fields = (*OperationData.Meta.fields, "actor_id", "reason")


class MovementData(s.ModelSerializer):
    location_id = s.UUIDField(source="balance.location_id")
    receipt_id = s.UUIDField(source="balance.receipt_id")

    class Meta:
        model = m.Movement
        fields = (
            "id",
            "operation_id",
            "allocation_id",
            "location_id",
            "receipt_id",
            "sequence",
            "physical_delta",
            "held_delta",
            "reserved_delta",
            "physical_after",
            "held_after",
            "reserved_after",
            "created_at",
        )

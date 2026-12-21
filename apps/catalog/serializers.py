from decimal import Decimal

from django.urls import reverse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.food_profiles.serializers import PublicFood

from .models import (
    SKU_PATTERN,
    SLUG_PATTERN,
    CatalogAuditEvent,
    Category,
    Product,
    ProductMedia,
    ProductVariant,
)
from .selectors import general_gallery, variant_gallery


class StrictInput(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict) and data.keys() - self.fields.keys():
            raise serializers.ValidationError(
                {"non_field_errors": ["Unexpected request fields."]}
            )
        return super().to_internal_value(data)


class Revision(StrictInput):
    expected_revision = serializers.IntegerField(min_value=1, max_value=2**63 - 1)


class PublicationRevision(Revision):
    food_profile_version_id = serializers.UUIDField(
        required=False,
        help_text="Required for a successful catalog submission or publication. Supply the same approved version on both requests.",
    )


class Decision(Revision):
    reason = serializers.CharField(max_length=250)


class CategoryCreate(StrictInput):
    name = serializers.CharField(max_length=120)
    slug = serializers.RegexField(SLUG_PATTERN, max_length=96)
    description = serializers.CharField(
        max_length=2000, allow_blank=True, required=False
    )
    display_order = serializers.IntegerField(
        min_value=0, max_value=2**31 - 1, required=False
    )


class Changes(Revision):
    def validate(self, attrs):
        if not attrs.keys() - {"expected_revision"}:
            raise serializers.ValidationError("Provide at least one field to update.")
        return attrs


class CategoryEdit(Changes):
    name = serializers.CharField(max_length=120, required=False)
    description = serializers.CharField(
        max_length=2000, allow_blank=True, required=False
    )
    display_order = serializers.IntegerField(
        min_value=0, max_value=2**31 - 1, required=False
    )


class ProductCreate(StrictInput):
    name = serializers.CharField(max_length=160)
    slug = serializers.RegexField(SLUG_PATTERN, max_length=96)
    description = serializers.CharField(
        max_length=5000, allow_blank=True, required=False
    )
    source_reference = serializers.CharField(
        max_length=250, allow_blank=True, required=False
    )
    category_ids = serializers.ListField(
        child=serializers.UUIDField(), max_length=50, required=False
    )

    def validate_category_ids(self, ids):
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError("Category IDs must be unique.")
        return ids


class ProductEdit(Changes):
    name = serializers.CharField(max_length=160, required=False)
    description = serializers.CharField(
        max_length=5000, allow_blank=True, required=False
    )
    source_reference = serializers.CharField(
        max_length=250, allow_blank=True, required=False
    )
    category_ids = serializers.ListField(
        child=serializers.UUIDField(), max_length=50, required=False
    )
    validate_category_ids = ProductCreate.validate_category_ids


class NetWeight(StrictInput):
    value = serializers.RegexField(
        r"\A(?:0|[1-9][0-9]{0,4})(?:\.[0-9]{1,3})?\Z", trim_whitespace=False
    )
    unit = serializers.ChoiceField(choices=ProductVariant.Unit.choices)

    def to_internal_value(self, data):
        if (
            isinstance(data, dict)
            and "value" in data
            and not isinstance(data["value"], str)
        ):
            raise serializers.ValidationError({"value": ["Use a decimal string."]})
        return super().to_internal_value(data)

    def validate(self, attrs):
        value = Decimal(attrs["value"])
        mg = value * (1000 if attrs["unit"] == "g" else 1_000_000)
        if not 1000 <= mg <= 5_000_000:
            raise serializers.ValidationError(
                {"value": ["Weight must be between 1 g and 5 kg."]}
            )
        return attrs


class VariantCreate(Revision):
    sku = serializers.RegexField(SKU_PATTERN, max_length=64)
    label = serializers.CharField(max_length=120)
    net_weight = NetWeight()
    packaging_type = serializers.ChoiceField(choices=ProductVariant.Packaging.choices)


class VariantEdit(Changes):
    label = serializers.CharField(max_length=120, required=False)
    net_weight = NetWeight(required=False)
    packaging_type = serializers.ChoiceField(
        choices=ProductVariant.Packaging.choices, required=False
    )


@extend_schema_field(OpenApiTypes.BINARY)
class ImageFile(serializers.FileField):
    pass


class ImageUpload(Revision):
    file = ImageFile()
    alt_text = serializers.CharField(max_length=250)
    display_order = serializers.IntegerField(
        min_value=0, max_value=2**31 - 1, required=False
    )
    variant_id = serializers.UUIDField(required=False)


class ImageEdit(Changes):
    alt_text = serializers.CharField(max_length=250, required=False)
    display_order = serializers.IntegerField(
        min_value=0, max_value=2**31 - 1, required=False
    )
    variant_id = serializers.UUIDField(required=False, allow_null=True)


class PageQuery(StrictInput):
    page = serializers.IntegerField(min_value=1, required=False)


class PublicProductQuery(PageQuery):
    q = serializers.CharField(max_length=120, required=False)
    category = serializers.RegexField(SLUG_PATTERN, max_length=96, required=False)
    sku = serializers.RegexField(SKU_PATTERN, max_length=64, required=False)
    min_weight_g = serializers.DecimalField(
        max_digits=7,
        decimal_places=3,
        min_value=Decimal("1"),
        max_value=Decimal("5000"),
        required=False,
    )
    max_weight_g = serializers.DecimalField(
        max_digits=7,
        decimal_places=3,
        min_value=Decimal("1"),
        max_value=Decimal("5000"),
        required=False,
    )
    ordering = serializers.ChoiceField(
        choices=["newest", "name", "-name", "relevance"], required=False
    )

    def validate(self, attrs):
        if attrs.get("min_weight_g", 1) > attrs.get("max_weight_g", 5000):
            raise serializers.ValidationError(
                {"max_weight_g": ["Must be at least min_weight_g."]}
            )
        if attrs.get("ordering") == "relevance" and "q" not in attrs:
            raise serializers.ValidationError(
                {"ordering": ["Relevance requires a search query."]}
            )
        return attrs


class RecordQuery(PageQuery):
    include_archived = serializers.BooleanField(required=False, default=False)


class StaffProductQuery(RecordQuery):
    status = serializers.ChoiceField(choices=Product.State.choices, required=False)
    category = serializers.RegexField(SLUG_PATTERN, max_length=96, required=False)


class AuditQuery(PageQuery):
    subject_id = serializers.UUIDField(required=False)
    action = serializers.CharField(max_length=40, required=False)
    since = serializers.DateTimeField(required=False)
    until = serializers.DateTimeField(required=False)

    def validate(self, attrs):
        if "since" in attrs and "until" in attrs:
            days = (attrs["until"] - attrs["since"]).total_seconds() / 86400
            if not 0 <= days <= 90:
                raise serializers.ValidationError(
                    {"until": ["Use a valid range of at most 90 days."]}
                )
        elif "since" in attrs or "until" in attrs:
            raise serializers.ValidationError("Provide both since and until.")
        return attrs


class PublicCategory(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ("id", "name", "slug", "description", "display_order")


class StaffCategory(PublicCategory):
    class Meta(PublicCategory.Meta):
        fields = (
            *PublicCategory.Meta.fields,
            "revision",
            "created_at",
            "updated_at",
            "archived_at",
        )


class PublicMedia(serializers.ModelSerializer):
    variant_id = serializers.UUIDField(allow_null=True)
    url = serializers.SerializerMethodField()

    class Meta:
        model = ProductMedia
        fields = (
            "id",
            "variant_id",
            "alt_text",
            "display_order",
            "is_primary",
            "width",
            "height",
            "content_type",
            "url",
        )

    def get_url(self, item: ProductMedia) -> str:
        return reverse(
            "catalog-public:media-content",
            kwargs={"slug": item.product.slug, "media_id": item.pk},
        )


class StaffMedia(PublicMedia):
    revision = serializers.IntegerField(source="product.revision")

    class Meta(PublicMedia.Meta):
        fields = (
            *PublicMedia.Meta.fields,
            "product_id",
            "revision",
            "byte_size",
            "archived_at",
        )

    def get_url(self, item: ProductMedia) -> str:
        return reverse(
            "catalog-staff:media-content",
            kwargs={"product_id": item.product_id, "media_id": item.pk},
        )


class PublicProduct(serializers.ModelSerializer):
    categories = PublicCategory(many=True, read_only=True)
    primary_image = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = ("id", "slug", "name", "categories", "primary_image")

    @extend_schema_field(PublicMedia(allow_null=True))
    def get_primary_image(self, product: Product):
        primary = next(
            (item for item in general_gallery(product) if item.is_primary), None
        )
        return PublicMedia(primary).data if primary is not None else None


class PublicProductDetail(PublicProduct):
    images = serializers.SerializerMethodField()
    food_information = PublicFood(source="food_profile_version", read_only=True)

    class Meta(PublicProduct.Meta):
        fields = (
            *PublicProduct.Meta.fields,
            "description",
            "images",
            "food_information",
        )

    @extend_schema_field(PublicMedia(many=True))
    def get_images(self, product: Product):
        return PublicMedia(general_gallery(product), many=True).data


class StaffProduct(serializers.ModelSerializer):
    categories = StaffCategory(many=True, read_only=True)
    published_by = serializers.UUIDField(
        source="published_by_id", read_only=True, allow_null=True
    )
    food_profile_version_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta:
        model = Product
        fields = (
            "id",
            "slug",
            "name",
            "description",
            "status",
            "revision",
            "food_scope_revision",
            "food_profile_version_id",
            "categories",
            "source_reference",
            "first_published_at",
            "published_at",
            "published_by",
            "created_at",
            "updated_at",
            "archived_at",
        )


class VariantBase(serializers.ModelSerializer):
    net_weight = serializers.SerializerMethodField()

    class Meta:
        model = ProductVariant
        fields = ("id", "sku", "label", "net_weight", "packaging_type")

    @extend_schema_field(NetWeight)
    def get_net_weight(self, variant: ProductVariant) -> dict:
        return {
            "value": format(variant.net_weight_value, ".3f"),
            "unit": variant.net_weight_unit,
        }


class PublicVariant(VariantBase):
    images = serializers.SerializerMethodField()
    primary_image = serializers.SerializerMethodField()

    class Meta(VariantBase.Meta):
        fields = (*VariantBase.Meta.fields, "images", "primary_image")

    @extend_schema_field(PublicMedia(many=True))
    def get_images(self, variant: ProductVariant):
        return PublicMedia(variant_gallery(variant), many=True).data

    @extend_schema_field(PublicMedia(allow_null=True))
    def get_primary_image(self, variant: ProductVariant):
        primary = next(
            (item for item in variant_gallery(variant) if item.is_primary), None
        )
        return PublicMedia(primary).data if primary is not None else None


class StaffVariant(VariantBase):
    revision = serializers.IntegerField(source="product.revision")

    class Meta(VariantBase.Meta):
        fields = (
            *VariantBase.Meta.fields,
            "product_id",
            "revision",
            "first_published_at",
            "archived_at",
        )


class CatalogAuditDetails(serializers.Serializer):
    fields = serializers.ListField(child=serializers.CharField(), required=False)
    product_id = serializers.UUIDField(required=False)
    archived_images = serializers.IntegerField(min_value=0, required=False)
    previous = serializers.ChoiceField(choices=Product.State.choices, required=False)
    status = serializers.ChoiceField(choices=Product.State.choices, required=False)
    reason = serializers.CharField(required=False, allow_blank=True)
    self_approved = serializers.BooleanField(required=False)
    food_version_id = serializers.UUIDField(required=False)
    food_state = serializers.CharField(required=False)


class AuditEvent(serializers.ModelSerializer):
    actor_id = serializers.UUIDField(read_only=True)
    details = CatalogAuditDetails(read_only=True)

    class Meta:
        model = CatalogAuditEvent
        fields = (
            "id",
            "actor_id",
            "action",
            "subject_type",
            "subject_id",
            "occurred_at",
            "correlation_id",
            "details",
        )

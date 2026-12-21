from uuid import uuid4

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import models
from django.db.models.functions import Cast
from django.db.models.lookups import LessThanOrEqual

SLUG_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
SKU_PATTERN = r"^[A-Z0-9]+([_-][A-Z0-9]+)*$"
SEARCH_VECTOR = SearchVector("name", "description", config="simple")


class CatalogRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    archived_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        abstract = True


class Category(CatalogRecord):
    name = models.CharField(max_length=120)
    slug = models.CharField(max_length=96, unique=True)
    description = models.TextField(blank=True)
    display_order = models.PositiveIntegerField(default=0)
    revision = models.PositiveBigIntegerField(default=1, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(slug__regex=SLUG_PATTERN),
                name="catalog_category_canonical_slug",
            ),
            models.CheckConstraint(
                condition=~models.Q(name="") & models.Q(revision__gte=1),
                name="catalog_category_required_fields",
            ),
        ]
        indexes = [
            models.Index(
                fields=["display_order", "id"],
                condition=models.Q(archived_at__isnull=True),
                name="catalog_category_public_idx",
            )
        ]


class Product(CatalogRecord):
    class State(models.TextChoices):
        DRAFT = "draft", "Draft"
        IN_REVIEW = "in_review", "In review"
        PUBLISHED = "published", "Published"
        ARCHIVED = "archived", "Archived"

    name = models.CharField(max_length=160)
    slug = models.CharField(max_length=96, unique=True)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=State.choices, default=State.DRAFT)
    revision = models.PositiveBigIntegerField(default=1, editable=False)
    source_reference = models.CharField(max_length=250, blank=True)
    food_scope_revision = models.PositiveBigIntegerField(default=1, editable=False)
    food_profile_version = models.ForeignKey(
        "food_profiles.FoodProfileVersion",
        null=True,
        on_delete=models.PROTECT,
        related_name="+",
        editable=False,
    )
    categories = models.ManyToManyField(
        Category, through="ProductCategory", related_name="products"
    )
    first_published_at = models.DateTimeField(null=True, editable=False)
    published_at = models.DateTimeField(null=True, editable=False)
    published_by = models.ForeignKey(
        "staff.StaffIdentity", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(slug__regex=SLUG_PATTERN),
                name="catalog_product_canonical_slug",
            ),
            models.CheckConstraint(
                condition=~models.Q(name="") & models.Q(revision__gte=1),
                name="catalog_product_required_fields",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status="archived", archived_at__isnull=False)
                    | models.Q(
                        status__in=["draft", "in_review", "published"],
                        archived_at__isnull=True,
                    )
                ),
                name="catalog_product_archive_state",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="published",
                        published_at__isnull=False,
                        first_published_at__isnull=False,
                        published_by__isnull=False,
                    )
                    | (
                        ~models.Q(status="published")
                        & models.Q(published_at__isnull=True, published_by__isnull=True)
                    )
                ),
                name="catalog_publication_state",
            ),
        ]
        indexes = [
            GinIndex(SEARCH_VECTOR, name="catalog_product_search_idx"),
            models.Index(
                fields=["-published_at", "id"],
                condition=models.Q(status="published"),
                name="catalog_product_public_idx",
            ),
        ]


CATALOG_PRODUCT_STATES = Product.State.choices


class ProductCategory(models.Model):
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="category_memberships"
    )
    category = models.ForeignKey(Category, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product", "category"],
                name="catalog_category_membership_unique",
            )
        ]
        indexes = [
            models.Index(
                fields=["category", "product"], name="catalog_category_product_idx"
            )
        ]


class ProductVariant(CatalogRecord):
    class Unit(models.TextChoices):
        GRAM = "g", "Grams"
        KILOGRAM = "kg", "Kilograms"

    class Packaging(models.TextChoices):
        JAR = "jar", "Jar"
        POUCH = "pouch", "Pouch"

    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="variants"
    )
    sku = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=120)
    net_weight_value = models.DecimalField(max_digits=8, decimal_places=3)
    net_weight_unit = models.CharField(max_length=2, choices=Unit.choices)
    net_weight_mg = models.GeneratedField(
        expression=Cast(
            models.F("net_weight_value")
            * models.Case(
                models.When(net_weight_unit="g", then=models.Value(1000)),
                default=models.Value(1_000_000),
            ),
            models.BigIntegerField(),
        ),
        output_field=models.BigIntegerField(),
        db_persist=True,
    )
    packaging_type = models.CharField(max_length=5, choices=Packaging.choices)
    first_published_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["id", "product"], name="catalog_variant_product_identity"
            ),
            models.CheckConstraint(
                condition=models.Q(sku__regex=SKU_PATTERN) & ~models.Q(label=""),
                name="catalog_variant_required_fields",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    net_weight_unit__in=["g", "kg"],
                    net_weight_mg__gte=1000,
                    net_weight_mg__lte=5_000_000,
                ),
                name="catalog_variant_weight_range",
            ),
            models.CheckConstraint(
                condition=models.Q(packaging_type__in=["jar", "pouch"]),
                name="catalog_variant_packaging",
            ),
        ]
        indexes = [
            models.Index(
                fields=["product", "net_weight_mg", "id"],
                condition=models.Q(archived_at__isnull=True),
                name="catalog_variant_weight_idx",
            )
        ]


class ProductMedia(CatalogRecord):
    class ContentType(models.TextChoices):
        JPEG = "image/jpeg", "JPEG"
        PNG = "image/png", "PNG"
        WEBP = "image/webp", "WebP"

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="media")
    variant = models.ForeignKey(
        ProductVariant, null=True, on_delete=models.PROTECT, related_name="media"
    )
    storage_key = models.CharField(max_length=80, unique=True, editable=False)
    content_type = models.CharField(max_length=12, choices=ContentType.choices)
    byte_size = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    alt_text = models.CharField(max_length=250)
    display_order = models.PositiveIntegerField(default=0)
    is_primary = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(alt_text="")
                & models.Q(
                    byte_size__gte=1,
                    byte_size__lte=5 * 1024 * 1024,
                    width__gt=0,
                    height__gt=0,
                    content_type__in=["image/jpeg", "image/png", "image/webp"],
                )
                & LessThanOrEqual(
                    Cast(models.F("width"), models.BigIntegerField())
                    * models.F("height"),
                    models.Value(16_000_000),
                ),
                name="catalog_media_supported_image",
            ),
            models.UniqueConstraint(
                fields=["product"],
                condition=models.Q(
                    archived_at__isnull=True, variant__isnull=True, is_primary=True
                ),
                name="catalog_one_general_primary",
            ),
            models.UniqueConstraint(
                fields=["variant"],
                condition=models.Q(
                    archived_at__isnull=True, variant__isnull=False, is_primary=True
                ),
                name="catalog_one_variant_primary",
            ),
        ]
        indexes = [
            models.Index(
                fields=["product", "display_order", "id"],
                condition=models.Q(archived_at__isnull=True),
                name="catalog_media_display_idx",
            )
        ]


class CatalogAuditEvent(models.Model):
    actor = models.ForeignKey("staff.StaffIdentity", on_delete=models.PROTECT)
    action = models.CharField(max_length=40)
    subject_type = models.CharField(max_length=16)
    subject_id = models.UUIDField()
    occurred_at = models.DateTimeField(auto_now_add=True)
    correlation_id = models.UUIDField(default=uuid4, editable=False)
    details = models.JSONField(default=dict)

    class Meta:
        indexes = [
            models.Index(
                fields=["subject_type", "subject_id", "-occurred_at"],
                name="catalog_audit_subject_idx",
            ),
            models.Index(fields=["-occurred_at", "-id"], name="catalog_audit_date_idx"),
        ]

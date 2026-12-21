from contextlib import contextmanager
from typing import Any
from uuid import UUID

from django.db import IntegrityError, connection, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from apps.staff.models import StaffIdentity, StaffSession
from apps.staff.services.identity import lock_active_staff_session

from ..models import (
    CatalogAuditEvent,
    Category,
    Product,
    ProductVariant,
)
from ..permissions import EDIT, OWNER, require_role

CATALOG_WRITE_LOCK = 597813992763481172
IDENTITY_CONSTRAINTS = {
    "catalog_category_slug_key",
    "catalog_product_slug_key",
    "catalog_productvariant_sku_key",
}


class CatalogConflict(APIException):
    status_code = 409


@contextmanager
def create_identity():
    try:
        with transaction.atomic():
            yield
    except IntegrityError as error:
        name = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
        if name in IDENTITY_CONSTRAINTS:
            raise CatalogConflict from None
        raise


def locked_actor(session: StaffSession, roles: frozenset[str]) -> StaffIdentity:
    actor = lock_active_staff_session(session)
    require_role(actor, roles)
    lock_catalog_writes()
    return actor


def lock_catalog_writes() -> None:
    # Repeatable catalog lock order: staff identity, catalog writes, parent, child.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [CATALOG_WRITE_LOCK])


def audit(
    actor: StaffIdentity,
    action: str,
    subject: Any,
    *,
    correlation_id: UUID | None = None,
    **details: Any,
) -> None:
    correlation = {"correlation_id": correlation_id} if correlation_id else {}
    CatalogAuditEvent.objects.create(
        actor=actor,
        action=action,
        subject_type={
            "productvariant": "variant",
            "productmedia": "media",
            "foodprofileversion": "food_version",
        }.get(subject._meta.model_name, subject._meta.model_name),
        subject_id=subject.pk,
        details=details,
        **correlation,
    )


def require_revision(record: Category | Product, expected_revision: int) -> None:
    if record.revision != expected_revision or record.archived_at is not None:
        raise CatalogConflict


def update_revision(record: Category | Product, *fields: str) -> None:
    record.revision += 1
    record.save(update_fields=[*fields, "revision", "updated_at"])


def lock_draft(product_id: UUID, expected_revision: int) -> Product:
    product = get_object_or_404(Product.objects.select_for_update(), pk=product_id)
    require_revision(product, expected_revision)
    if product.status != Product.State.DRAFT:
        raise CatalogConflict
    return product


@transaction.atomic
def create_category(session: StaffSession, values: dict[str, Any]) -> Category:
    actor = locked_actor(session, EDIT)
    with create_identity():
        category = Category.objects.create(**values)
    audit(actor, "category_created", category)
    return category


@transaction.atomic
def change_category(
    session: StaffSession,
    category_id: UUID,
    expected_revision: int,
    values: dict[str, Any],
) -> Category:
    actor = locked_actor(session, EDIT)
    category = get_object_or_404(Category.objects.select_for_update(), pk=category_id)
    require_revision(category, expected_revision)
    for field, value in values.items():
        setattr(category, field, value)
    update_revision(category, *values)
    audit(actor, "category_updated", category, fields=sorted(values))
    return category


@transaction.atomic
def archive_category(
    session: StaffSession,
    category_id: UUID,
    expected_revision: int,
    reason: str,
) -> Category:
    actor = locked_actor(session, OWNER)
    category = get_object_or_404(Category.objects.select_for_update(), pk=category_id)
    require_revision(category, expected_revision)
    if category.products.filter(archived_at__isnull=True).exists():
        raise CatalogConflict
    category.archived_at = timezone.now()
    update_revision(category, "archived_at")
    audit(actor, "category_archived", category, reason=reason)
    return category


def assign_categories(product: Product, ids: list[UUID]) -> None:
    categories = list(
        Category.objects.filter(pk__in=ids, archived_at__isnull=True).order_by("pk")
    )
    if len(categories) != len(set(ids)):
        raise ValidationError({"category_ids": ["Use existing, active category IDs."]})
    product.categories.set(categories, clear=False)


@transaction.atomic
def create_product(session: StaffSession, values: dict[str, Any]) -> Product:
    actor = locked_actor(session, EDIT)
    values = values.copy()
    categories = values.pop("category_ids", [])
    with create_identity():
        product = Product.objects.create(**values)
    assign_categories(product, categories)
    audit(actor, "product_created", product)
    return product


@transaction.atomic
def change_product(
    session: StaffSession,
    product_id: UUID,
    expected_revision: int,
    values: dict[str, Any],
) -> Product:
    actor = locked_actor(session, EDIT)
    product = lock_draft(product_id, expected_revision)
    changed = sorted(values)
    values = values.copy()
    if "category_ids" in values:
        assign_categories(product, values.pop("category_ids"))
    for field, value in values.items():
        setattr(product, field, value)
    update_revision(product, *values)
    audit(actor, "product_updated", product, fields=changed)
    return product


@transaction.atomic
def create_variant(
    session: StaffSession,
    product_id: UUID,
    expected_revision: int,
    values: dict[str, Any],
) -> ProductVariant:
    actor = locked_actor(session, EDIT)
    product = lock_draft(product_id, expected_revision)
    with create_identity():
        variant = ProductVariant.objects.create(product=product, **values)
    update_revision(product)
    audit(actor, "variant_created", variant, product_id=str(product.pk))
    return variant


@transaction.atomic
def change_variant(
    session: StaffSession,
    product_id: UUID,
    variant_id: UUID,
    expected_revision: int,
    values: dict[str, Any],
) -> ProductVariant:
    actor = locked_actor(session, EDIT)
    product = lock_draft(product_id, expected_revision)
    variant = get_object_or_404(product.variants.select_for_update(), pk=variant_id)
    if variant.archived_at is not None:
        raise CatalogConflict
    if variant.first_published_at and any(
        field in values and values[field] != getattr(variant, field)
        for field in ("net_weight_value", "net_weight_unit", "packaging_type")
    ):
        raise CatalogConflict
    for field, value in values.items():
        setattr(variant, field, value)
    variant.save(update_fields=[*values, "updated_at"])
    update_revision(product)
    audit(
        actor,
        "variant_updated",
        variant,
        product_id=str(product.pk),
        fields=sorted(values),
    )
    return variant


@transaction.atomic
def archive_variant(
    session: StaffSession,
    product_id: UUID,
    variant_id: UUID,
    expected_revision: int,
    reason: str,
) -> ProductVariant:
    actor = locked_actor(session, OWNER)
    product = lock_draft(product_id, expected_revision)
    variant = get_object_or_404(product.variants.select_for_update(), pk=variant_id)
    if variant.archived_at is not None:
        raise CatalogConflict
    now = timezone.now()
    variant.archived_at = now
    variant.save(update_fields=["archived_at", "updated_at"])
    images = variant.media.filter(archived_at__isnull=True).update(
        archived_at=now, updated_at=now
    )
    update_revision(product)
    audit(
        actor,
        "variant_archived",
        variant,
        product_id=str(product.pk),
        reason=reason,
        archived_images=images,
    )
    return variant

from enum import StrEnum
from uuid import UUID, uuid4

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.staff.models import StaffSession

from ..models import CatalogAuditEvent, Product
from ..permissions import EDIT, OWNER
from .catalog import (
    CatalogConflict,
    audit,
    locked_actor,
    require_revision,
    update_revision,
)
from .food_workflow import publication_version

State = Product.State


class Action(StrEnum):
    SUBMIT = "submit"
    PUBLISH = "publish"
    RETURN = "return"
    WITHDRAW = "withdraw"
    ARCHIVE = "archive"


TRANSITIONS = {
    Action.SUBMIT: ({State.DRAFT}, State.IN_REVIEW),
    Action.PUBLISH: ({State.IN_REVIEW}, State.PUBLISHED),
    Action.RETURN: ({State.IN_REVIEW}, State.DRAFT),
    Action.WITHDRAW: ({State.PUBLISHED}, State.DRAFT),
    Action.ARCHIVE: ({State.DRAFT, State.IN_REVIEW, State.PUBLISHED}, State.ARCHIVED),
}


def validate_ready(product: Product) -> None:
    errors = {}
    if not product.description.strip():
        errors["description"] = ["A product description is required."]
    if not product.source_reference.strip():
        errors["source_reference"] = ["A source reference is required."]
    if not product.categories.filter(archived_at__isnull=True).exists():
        errors["category_ids"] = ["Assign at least one active category."]
    if not product.variants.filter(archived_at__isnull=True).exists():
        errors["variants"] = ["Add at least one active variant."]
    if not product.media.filter(
        archived_at__isnull=True, variant__isnull=True, is_primary=True
    ).exists():
        errors["media"] = ["Select a general primary image."]
    if errors:
        raise ValidationError(errors)


@transaction.atomic
def transition(
    session: StaffSession,
    product_id: UUID,
    action: Action,
    expected_revision: int,
    reason: str = "",
    food_profile_version_id: UUID | None = None,
) -> Product:
    actor = locked_actor(session, EDIT if action == Action.SUBMIT else OWNER)
    product = get_object_or_404(Product.objects.select_for_update(), pk=product_id)
    require_revision(product, expected_revision)
    allowed, state = TRANSITIONS[action]
    if product.status not in allowed:
        raise CatalogConflict
    if action in {Action.SUBMIT, Action.PUBLISH}:
        validate_ready(product)
        binding = publication_version(product, food_profile_version_id)
        if action == Action.PUBLISH and product.food_profile_version_id != binding.pk:
            raise CatalogConflict
        product.food_profile_version = binding
    else:
        product.food_profile_version = None
    previous = product.status
    product.status = state
    if action == Action.PUBLISH:
        now = timezone.now()
        product.first_published_at = product.first_published_at or now
        product.published_at = now
        product.published_by = actor
        product.variants.filter(
            archived_at__isnull=True, first_published_at__isnull=True
        ).update(first_published_at=now)
    else:
        product.published_at = None
        product.published_by = None
    if action == Action.ARCHIVE:
        product.archived_at = timezone.now()
    update_revision(
        product,
        "status",
        "first_published_at",
        "published_at",
        "published_by",
        "archived_at",
        "food_profile_version",
    )
    details = {"previous": previous, "status": state, "reason": reason}
    if action == Action.PUBLISH:
        submitted_by = (
            CatalogAuditEvent.objects.filter(
                subject_id=product.pk, action="product_submit"
            )
            .order_by("-id")
            .values_list("actor_id", flat=True)
            .first()
        )
        details["self_approved"] = submitted_by == actor.pk
    correlation = uuid4()
    audit(
        actor, f"product_{action.value}", product, correlation_id=correlation, **details
    )
    if action == Action.PUBLISH:
        audit(
            actor,
            "product_food_bound",
            product,
            correlation_id=correlation,
            food_version_id=str(binding.pk),
        )
    return product

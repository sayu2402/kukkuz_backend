from datetime import datetime
from uuid import UUID, uuid4

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.food_profiles import models as food
from apps.food_profiles import services
from apps.staff.models import StaffIdentity, StaffSession

from ..models import CatalogAuditEvent, Product
from ..permissions import EDIT, OWNER
from .catalog import (
    CatalogConflict,
    audit,
    locked_actor,
    require_revision,
    update_revision,
)

State = food.FoodProfileVersion.State


def lock_product(session, roles, product_id, expected_catalog_revision):
    actor = locked_actor(session, roles)
    product = get_object_or_404(Product.objects.select_for_update(), pk=product_id)
    require_revision(product, expected_catalog_revision)
    return actor, product


def lock_version(product: Product, version_id: UUID, expected_revision: int):
    get_object_or_404(food.FoodProfile.objects.select_for_update(), pk=product.pk)
    version = get_object_or_404(
        food.FoodProfileVersion.objects.select_for_update(),
        pk=version_id,
        profile_id=product.pk,
        discarded_at=None,
    )
    if version.revision != expected_revision:
        raise CatalogConflict
    return version


def sku_scope(product: Product) -> tuple[dict, dict]:
    return (
        product.variants.filter(archived_at=None).in_bulk(),
        dict(product.media.filter(archived_at=None).values_list("pk", "variant_id")),
    )


@transaction.atomic
def create(
    session: StaffSession,
    product_id: UUID,
    expected_catalog_revision: int,
    *,
    synthetic: bool,
    predecessor_id: UUID | None = None,
):
    actor, product = lock_product(session, EDIT, product_id, expected_catalog_revision)
    if synthetic and not settings.CATALOG_SYNTHETIC_PUBLICATION:
        raise CatalogConflict
    profile, _ = food.FoodProfile.objects.select_for_update().get_or_create(
        product=product
    )
    if profile.versions.filter(
        state__in=[State.DRAFT, State.SUBMITTED], discarded_at=None
    ).exists():
        raise CatalogConflict
    predecessor = None
    if predecessor_id:
        predecessor = get_object_or_404(profile.versions, pk=predecessor_id)
        if (
            predecessor.state in {State.DRAFT, State.SUBMITTED}
            or predecessor.synthetic != synthetic
        ):
            raise CatalogConflict
    version = services.create_version(
        profile, actor, synthetic=synthetic, predecessor=predecessor
    )
    audit(actor, "food_draft_created", version, product_id=str(product.pk))
    return version


@transaction.atomic
def edit(
    session: StaffSession,
    product_id: UUID,
    version_id: UUID,
    expected_revision: int,
    expected_catalog_revision: int,
    *,
    changes: dict | None = None,
    evidence: list | None = None,
):
    actor, product = lock_product(session, EDIT, product_id, expected_catalog_revision)
    version = lock_version(product, version_id, expected_revision)
    if version.state != State.DRAFT:
        raise CatalogConflict
    variants, panels = sku_scope(product)
    if changes is not None:
        services.edit_draft(version, changes, variants, panels)
        audit(
            actor,
            "food_draft_updated",
            version,
            product_id=str(product.pk),
            fields=sorted(changes),
        )
    elif evidence is not None:
        services.replace_evidence(version, evidence, variants)
        audit(actor, "food_evidence_updated", version, product_id=str(product.pk))
    else:
        version.discarded_at = timezone.now()
        version.revision += 1
        version.save(update_fields=["discarded_at", "revision", "updated_at"])
        audit(actor, "food_draft_discarded", version, product_id=str(product.pk))
    return version


def record_decision(
    version,
    actor,
    state,
    correlation,
    *,
    reason="",
    evidence=None,
    verification_reference="",
):
    version.state = state
    version.revision += 1
    version.save(
        update_fields=[
            "state",
            "revision",
            "reviewed_scope_revision",
            "checklist",
            "valid_until",
            "updated_at",
        ]
    )
    food.FoodDecision.objects.create(
        version=version,
        actor=actor,
        action=state,
        reason=reason,
        evidence=evidence,
        verification_reference=verification_reference,
        correlation_id=correlation,
    )
    audit(
        actor,
        f"food_{state}",
        version,
        correlation_id=correlation,
        product_id=str(version.profile_id),
        food_state=state,
    )


def clear_binding(
    product: Product, version, actor: StaffIdentity, correlation: UUID
) -> None:
    if product.food_profile_version_id != version.pk:
        return
    product.food_profile_version = None
    product.status = Product.State.DRAFT
    product.published_at = None
    product.published_by = None
    update_revision(
        product, "status", "food_profile_version", "published_at", "published_by"
    )
    audit(
        actor,
        "product_food_unbound",
        product,
        correlation_id=correlation,
        food_version_id=str(version.pk),
    )


@transaction.atomic
def review(
    session: StaffSession,
    product_id: UUID,
    version_id: UUID,
    target: str,
    expected_revision: int,
    expected_catalog_revision: int,
    *,
    reason: str = "",
    valid_until: datetime | None = None,
    qualified_evidence_id: UUID | None = None,
    verification_reference: str = "",
):
    actor, product = lock_product(
        session,
        EDIT if target == State.SUBMITTED else OWNER,
        product_id,
        expected_catalog_revision,
    )
    version = lock_version(product, version_id, expected_revision)
    source = {
        State.SUBMITTED: State.DRAFT,
        State.APPROVED: State.SUBMITTED,
        State.REJECTED: State.SUBMITTED,
        State.REVOKED: State.APPROVED,
    }
    if version.state != source[target]:
        raise CatalogConflict
    if (
        version.synthetic
        and target in {State.SUBMITTED, State.APPROVED}
        and not settings.CATALOG_SYNTHETIC_PUBLICATION
    ):
        raise CatalogConflict
    correlation = uuid4()
    qualified = None
    if target == State.APPROVED and (
        version.reviewed_scope_revision != product.food_scope_revision
        or version.checklist != services.CHECKLIST
    ):
        raise CatalogConflict
    if target in {State.SUBMITTED, State.APPROVED}:
        services.validate_ready(version, *sku_scope(product))
    if target == State.SUBMITTED:
        version.reviewed_scope_revision = product.food_scope_revision
        version.checklist = services.CHECKLIST
    elif target == State.APPROVED:
        if valid_until is None:
            raise ValidationError(
                {"valid_until": ["Approval requires a review deadline."]}
            )
        services.check_validity(version, valid_until)
        submitted = version.decisions.get(action=State.SUBMITTED)
        self_approved = actor.pk in {submitted.actor_id, version.created_by_id} or (
            CatalogAuditEvent.objects.filter(
                subject_type="food_version",
                subject_id=version.pk,
                actor=actor,
                action__in=["food_draft_updated", "food_evidence_updated"],
            ).exists()
        )
        if not version.synthetic:
            qualified = version.evidence.filter(
                pk=qualified_evidence_id,
                kind=food.EvidenceKind.QUALIFIED_REVIEW,
                variant_id=None,
            ).first()
            if (
                qualified is None
                or not qualified.reviewer_name.strip()
                or not qualified.reviewer_qualification.strip()
                or not verification_reference.strip()
                or self_approved
            ):
                raise ValidationError(
                    {
                        "qualified_evidence_id": [
                            "Commercial approval requires a separate owner and independently verified qualified review evidence."
                        ]
                    }
                )
        prior = (
            version.profile.versions.select_for_update()
            .filter(state=State.APPROVED)
            .first()
        )
        if prior:
            record_decision(prior, actor, State.SUPERSEDED, correlation)
            clear_binding(product, prior, actor, correlation)
        version.valid_until = valid_until
        audit(
            actor,
            "food_approval_review",
            version,
            correlation_id=correlation,
            self_approved=self_approved,
        )
    elif target == State.REVOKED:
        clear_binding(product, version, actor, correlation)
    record_decision(
        version,
        actor,
        target,
        correlation,
        reason=reason,
        evidence=qualified,
        verification_reference=verification_reference,
    )
    return version


def publication_version(product: Product, version_id: UUID | None):
    if (
        version_id is None
        or not food.FoodProfile.objects.select_for_update()
        .filter(pk=product.pk)
        .first()
    ):
        raise CatalogConflict
    version = (
        food.FoodProfileVersion.objects.select_for_update()
        .filter(
            pk=version_id,
            profile_id=product.pk,
            state=State.APPROVED,
            valid_until__gt=timezone.now(),
            checklist=services.CHECKLIST,
            reviewed_scope_revision=product.food_scope_revision,
        )
        .first()
    )
    if version is None:
        raise CatalogConflict
    enabled = (
        settings.CATALOG_SYNTHETIC_PUBLICATION
        if version.synthetic
        else settings.CATALOG_COMMERCIAL_PUBLICATION
    )
    if not enabled or not services.covered(version, *sku_scope(product)):
        raise CatalogConflict
    return version

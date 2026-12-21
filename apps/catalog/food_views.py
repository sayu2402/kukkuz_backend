from uuid import UUID

from django.shortcuts import get_object_or_404
from django.urls import path
from rest_framework import serializers
from rest_framework.response import Response

from apps.food_profiles import models as food
from apps.food_profiles import serializers as fields
from apps.food_profiles.services import active_references

from . import selectors
from .models import Product
from .permissions import AUDIT, EDIT, OWNER
from .serializers import PageQuery
from .services import food_workflow
from .views import PublicView, StaffView, documented, page, payload, validated

PUBLIC_TAG = "food-information"
STAFF_TAG = "staff-food-profiles"
State = food.FoodProfileVersion.State


def food_schema(summary, description, output=None, *, staff=False, **kwargs):
    return documented(
        summary,
        description,
        output,
        staff=staff,
        tag=STAFF_TAG if staff else PUBLIC_TAG,
        **kwargs,
    )


def staff_version(product_id, version_id):
    return get_object_or_404(
        food.FoodProfileVersion, profile_id=product_id, pk=version_id, discarded_at=None
    )


class ProductFoodView(PublicView):
    @food_schema(
        "Get published food information",
        "Returns the food declarations bound to the visible product.",
        fields.PublicFood,
        errors=(404,),
    )
    def get(self, request, slug: str):
        product = get_object_or_404(
            selectors.public_products().select_related("food_profile_version"),
            slug=slug,
        )
        return payload(fields.PublicFood, product.food_profile_version)


class VariantFoodView(PublicView):
    @food_schema(
        "Get published variant food information",
        "Returns the same approved food version with the selected SKU label.",
        fields.PublicVariantFood,
        errors=(404,),
    )
    def get(self, request, slug: str, variant_id: UUID):
        product = get_object_or_404(
            selectors.public_products().select_related("food_profile_version"),
            slug=slug,
        )
        label = get_object_or_404(
            product.food_profile_version.labels.select_related("variant__product"),
            variant_id=variant_id,
        )
        return payload(
            fields.PublicVariantFood,
            {"food_information": product.food_profile_version, "label": label},
        )


class VersionsView(StaffView):
    @food_schema(
        "List food-profile versions",
        "Lists active working versions and decision history by version number.",
        fields.VersionSummary,
        staff=True,
        query=PageQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request, product_id: UUID):
        validated(PageQuery, request.query_params)
        get_object_or_404(Product, pk=product_id)
        rows = food.FoodProfileVersion.objects.filter(
            profile_id=product_id, discarded_at=None
        ).order_by("-number", "id")
        return page(request, rows, fields.VersionSummary)

    @food_schema(
        "Create a food-profile draft",
        "Creates an empty draft or forks an earlier version. Evidence must be attached again.",
        fields.StaffVersion,
        staff=True,
        request=fields.NewVersion,
        code=201,
        errors=(404, 409),
    )
    def post(self, request, product_id: UUID):
        row = food_workflow.create(
            request.auth, product_id, **validated(fields.NewVersion, request.data)
        )
        return payload(fields.StaffVersion, row, code=201)


class VersionView(StaffView):
    @food_schema(
        "Read a food-profile version",
        "Returns food declarations and label data for catalog staff.",
        fields.StaffVersion,
        staff=True,
        errors=(404,),
    )
    def get(self, request, product_id: UUID, version_id: UUID):
        return payload(fields.StaffVersion, staff_version(product_id, version_id))

    @food_schema(
        "Edit a food-profile draft",
        "Replaces each supplied section. Both the product and draft revisions must be current.",
        fields.StaffVersion,
        staff=True,
        request=fields.DraftInput,
        errors=(404, 409),
    )
    def patch(self, request, product_id: UUID, version_id: UUID):
        values = validated(fields.DraftInput, request.data)
        row = food_workflow.edit(
            request.auth,
            product_id,
            version_id,
            values.pop("expected_revision"),
            values.pop("expected_catalog_revision"),
            changes=values,
        )
        return payload(fields.StaffVersion, row)

    @food_schema(
        "Discard a food-profile draft",
        "Discards an unsubmitted draft and retains its audit history. The revisions are query parameters.",
        staff=True,
        csrf=True,
        query=fields.FoodRevision,
        code=204,
        errors=(404, 409),
    )
    def delete(self, request, product_id: UUID, version_id: UUID):
        food_workflow.edit(
            request.auth,
            product_id,
            version_id,
            **validated(fields.FoodRevision, request.query_params),
        )
        return Response(status=204)


class EvidenceView(StaffView):
    read_roles = EDIT

    @food_schema(
        "Read private food evidence references",
        "Returns evidence locators and authoring notes to owners and operators. The service does not retrieve evidence.",
        fields.EvidenceList,
        staff=True,
        errors=(404,),
    )
    def get(self, request, product_id: UUID, version_id: UUID):
        return payload(fields.EvidenceList, staff_version(product_id, version_id))

    @food_schema(
        "Replace draft evidence references",
        "Stores supplied references without retrieving external documents.",
        fields.EvidenceList,
        staff=True,
        request=fields.EvidenceInput,
        errors=(404, 409),
    )
    def put(self, request, product_id: UUID, version_id: UUID):
        row = food_workflow.edit(
            request.auth,
            product_id,
            version_id,
            **validated(fields.EvidenceInput, request.data),
        )
        return payload(fields.EvidenceList, row)


class SubmitView(StaffView):
    @food_schema(
        "Submit a food-profile draft",
        "Validates the declarations and freezes the exact reviewed catalog scope for approval.",
        fields.StaffVersion,
        staff=True,
        request=fields.FoodRevision,
        errors=(404, 409),
    )
    def post(self, request, product_id: UUID, version_id: UUID):
        return decide(
            request, product_id, version_id, State.SUBMITTED, fields.FoodRevision
        )


def decide(request, product_id, version_id, target, serializer):
    row = food_workflow.review(
        request.auth,
        product_id,
        version_id,
        target,
        **validated(serializer, request.data),
    )
    return payload(fields.StaffVersion, row)


class ApproveView(StaffView):
    write_roles = OWNER

    @food_schema(
        "Approve a submitted food profile",
        "Records owner approval and supersedes the prior version. Commercial decisions require qualified evidence and independent verification.",
        fields.StaffVersion,
        staff=True,
        request=fields.ApprovalInput,
        errors=(404, 409),
    )
    def post(self, request, product_id: UUID, version_id: UUID):
        return decide(
            request, product_id, version_id, State.APPROVED, fields.ApprovalInput
        )


class RejectView(StaffView):
    write_roles = OWNER

    @food_schema(
        "Reject a submitted food profile",
        "Preserves the sealed submission and records the owner's decision.",
        fields.StaffVersion,
        staff=True,
        request=fields.DecisionInput,
        errors=(404, 409),
    )
    def post(self, request, product_id: UUID, version_id: UUID):
        return decide(
            request, product_id, version_id, State.REJECTED, fields.DecisionInput
        )


class RevokeView(StaffView):
    write_roles = OWNER

    @food_schema(
        "Revoke a food approval",
        "Revokes the existing approval and atomically clears any catalog publication binding.",
        fields.StaffVersion,
        staff=True,
        request=fields.DecisionInput,
        errors=(404, 409),
    )
    def post(self, request, product_id: UUID, version_id: UUID):
        return decide(
            request, product_id, version_id, State.REVOKED, fields.DecisionInput
        )


class AllergenReferencesView(StaffView):
    @food_schema(
        "List current allergen references",
        "Returns the effective reference codes and official citations used during review.",
        fields.AllergenCode,
        staff=True,
        query=PageQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request):
        validated(PageQuery, request.query_params)
        return page(request, active_references().order_by("code"), fields.AllergenCode)


class FoodAuditQuery(PageQuery):
    version_id = serializers.UUIDField(required=False)


class DecisionsView(StaffView):
    read_roles = AUDIT

    @food_schema(
        "List food-profile review decisions",
        "Returns audit metadata without evidence locators or internal review notes.",
        fields.DecisionHistory,
        staff=True,
        query=FoodAuditQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request):
        query = validated(FoodAuditQuery, request.query_params)
        query.pop("page", None)
        return page(
            request,
            food.FoodDecision.objects.filter(**query).order_by("-occurred_at", "-id"),
            fields.DecisionHistory,
        )


public_patterns = [
    path(
        "products/<slug:slug>/food-information/",
        ProductFoodView.as_view(),
        name="food-information",
    ),
    path(
        "products/<slug:slug>/variants/<uuid:variant_id>/food-information/",
        VariantFoodView.as_view(),
        name="variant-food-information",
    ),
]

VERSIONS = "products/<uuid:product_id>/food-profiles/versions/"
VERSION = VERSIONS + "<uuid:version_id>/"
staff_patterns = [
    path(VERSIONS, VersionsView.as_view(), name="food-versions"),
    path(VERSION, VersionView.as_view(), name="food-version"),
    path(VERSION + "evidence/", EvidenceView.as_view(), name="food-evidence"),
    path(VERSION + "submit/", SubmitView.as_view(), name="food-submit"),
    path(VERSION + "approve/", ApproveView.as_view(), name="food-approve"),
    path(VERSION + "reject/", RejectView.as_view(), name="food-reject"),
    path(VERSION + "revoke/", RevokeView.as_view(), name="food-revoke"),
    path(
        "food-profiles/allergens/",
        AllergenReferencesView.as_view(),
        name="food-allergen-references",
    ),
    path("food-profiles/audit/", DecisionsView.as_view(), name="food-audit"),
]

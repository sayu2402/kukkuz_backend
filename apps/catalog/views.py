from decimal import Decimal
from functools import cache
from uuid import UUID

from django.db.models import Prefetch
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.utils.mediatypes import media_type_matches

from apps.staff.authentication import StaffSessionAuthentication
from common.api.pagination import BusinessPageNumberPagination
from common.api.responses import success_response
from common.api.schemas import ErrorEnvelope, success_schema
from common.api.views import BusinessAPIView

from . import selectors
from . import serializers as fields
from .models import CatalogAuditEvent, Category, Product, ProductMedia
from .permissions import AUDIT, EDIT, OWNER, READ, CatalogPermission
from .services import catalog, media, publication

CSRF = OpenApiParameter(
    "X-CSRFToken",
    str,
    OpenApiParameter.HEADER,
    required=True,
    description="Use data.csrf_token from the staff CSRF endpoint with the staff session cookie.",
)
CATALOG_TAG = "catalog"
STAFF_TAG = "staff-catalog"


@cache
def envelope_schema(output, paginated):
    name = output.__name__
    data = output()
    if paginated:
        name += "Page"
        data = inline_serializer(
            f"{name}Data",
            {
                "results": output(many=True),
                "count": serializers.IntegerField(min_value=0),
                "next": serializers.URLField(allow_null=True),
                "previous": serializers.URLField(allow_null=True),
            },
        )
    return success_schema(f"{name}Envelope", data)


def documented(
    summary,
    description,
    output=None,
    *,
    request=None,
    query=None,
    staff=False,
    code=200,
    paginated=False,
    binary=False,
    errors=(),
    tag=None,
    csrf=False,
):
    headers = [
        OpenApiParameter("Cache-Control", str, OpenApiParameter.HEADER, response=True)
    ]
    if query:
        headers.append(query)
    if staff and (request or csrf):
        headers.append(CSRF)
    codes = {406, 500, *errors}
    if staff:
        codes.add(403)
    if request:
        codes.update({400, 415})
    if query:
        codes.add(400)
    if code == 204:
        success = {204: None}
    elif binary:
        success = {
            (200, value): OpenApiTypes.BINARY
            for value in ProductMedia.ContentType.values
        }
    else:
        success = {code: envelope_schema(output, paginated)}
    return extend_schema(
        summary=summary,
        description=description,
        request=request,
        operation_id=f"catalog_{output.__name__}_list" if paginated else None,
        responses={**success, **{status: ErrorEnvelope for status in sorted(codes)}},
        parameters=headers,
        tags=[tag or (STAFF_TAG if staff else CATALOG_TAG)],
        auth=None if staff else [],
    )


def validated(serializer_class, data) -> dict:
    serializer = serializer_class(data=data)
    serializer.is_valid(raise_exception=True)
    return dict(serializer.validated_data)


def payload(serializer_class, record, *, code=200) -> Response:
    return success_response(serializer_class(record).data, status_code=code)


def page(request: Request, queryset, serializer_class) -> Response:
    paginator = BusinessPageNumberPagination()
    paginator.page_size = 25
    records = paginator.paginate_queryset(queryset, request)
    return paginator.get_paginated_response(serializer_class(records, many=True).data)


def visible_rows(queryset, filters):
    if not filters.get("include_archived"):
        queryset = queryset.filter(archived_at__isnull=True)
    return queryset


def variant_values(values: dict) -> dict:
    weight = values.pop("net_weight", None)
    if weight:
        values.update(
            net_weight_unit=weight["unit"], net_weight_value=Decimal(weight["value"])
        )
    return values


def deliver(image: ProductMedia) -> FileResponse:
    try:
        file = media.storage().open(image.storage_key, "rb")
    except FileNotFoundError:
        raise Http404 from None
    response = FileResponse(file, content_type=image.content_type)
    response["X-Content-Type-Options"] = "nosniff"
    return response


def prefetch_general():
    return Prefetch(
        "media",
        queryset=selectors.eligible_media().filter(variant__isnull=True),
        to_attr="general_images",
    )


class CatalogView(BusinessAPIView):
    def finalize_response(self, request, response, *args, **kwargs):
        result = super().finalize_response(request, response, *args, **kwargs)
        result["Cache-Control"] = "no-store"
        return result


class PublicView(CatalogView):
    authentication_classes = []
    permission_classes = [AllowAny]


class StaffView(CatalogView):
    authentication_classes = [StaffSessionAuthentication]
    permission_classes = [CatalogPermission]
    parser_classes = [JSONParser]
    read_roles = READ
    write_roles = EDIT


class PublicCategoriesView(PublicView):
    @documented(
        "Browse catalog categories",
        "Lists active categories with eligible published products.",
        fields.PublicCategory,
        query=fields.PageQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request: Request) -> Response:
        validated(fields.PageQuery, request.query_params)
        return page(request, selectors.public_categories(), fields.PublicCategory)


class PublicCategoryView(PublicView):
    @documented(
        "Get a public category",
        "Returns a category with eligible published products.",
        fields.PublicCategory,
        errors=(404,),
    )
    def get(self, request: Request, slug: str) -> Response:
        return payload(
            fields.PublicCategory,
            get_object_or_404(selectors.public_categories(), slug=slug),
        )


class PublicProductsView(PublicView):
    @documented(
        "Browse and search catalog products",
        "Searches public text and supports category, SKU and exact normalized weight filters. Lists use stable ordering.",
        fields.PublicProduct,
        query=fields.PublicProductQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request: Request) -> Response:
        filters = validated(fields.PublicProductQuery, request.query_params)
        products = selectors.product_list(filters).prefetch_related(
            "categories", prefetch_general()
        )
        return page(request, products, fields.PublicProduct)


class PublicProductView(PublicView):
    @documented(
        "Get a published product",
        "Returns public copy, categories and the ordered general gallery.",
        fields.PublicProductDetail,
        errors=(404,),
    )
    def get(self, request: Request, slug: str) -> Response:
        product = get_object_or_404(
            selectors.public_products()
            .select_related("food_profile_version")
            .prefetch_related("categories", prefetch_general()),
            slug=slug,
        )
        return payload(fields.PublicProductDetail, product)


def public_variants(slug: str):
    product = get_object_or_404(
        selectors.public_products().prefetch_related(prefetch_general()), slug=slug
    )
    return (
        product.variants.filter(
            archived_at__isnull=True,
            product__in=selectors.public_products().filter(
                food_profile_version_id=product.food_profile_version_id
            ),
        )
        .order_by("id")
        .prefetch_related(
            Prefetch(
                "media", queryset=selectors.eligible_media(), to_attr="variant_images"
            )
        )
    )


class PublicVariantsView(PublicView):
    @documented(
        "List published product variants",
        "Returns active variants with their own gallery followed by general fallback images.",
        fields.PublicVariant,
        query=fields.PageQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request: Request, slug: str) -> Response:
        validated(fields.PageQuery, request.query_params)
        return page(request, public_variants(slug), fields.PublicVariant)


class PublicVariantView(PublicView):
    @documented(
        "Get a published product variant",
        "Returns an active variant. Its primary image takes precedence over the general primary.",
        fields.PublicVariant,
        errors=(404,),
    )
    def get(self, request: Request, slug: str, variant_id: UUID) -> Response:
        return payload(
            fields.PublicVariant,
            get_object_or_404(public_variants(slug), pk=variant_id),
        )


class ImageNegotiation(DefaultContentNegotiation):
    def select_renderer(self, request, renderers, format_suffix=None):
        if any(
            media_type_matches(accepted, image_type)
            for accepted in self.get_accept_list(request)
            for image_type in ProductMedia.ContentType.values
        ):
            # FileResponse sets its own media type. Errors keep the JSON renderer.
            return renderers[0], renderers[0].media_type
        return super().select_renderer(request, renderers, format_suffix)


class PublicMediaContentView(PublicView):
    content_negotiation_class = ImageNegotiation

    @documented(
        "Load a public catalog image",
        "Serves verified image bytes only while the product and associated variant remain publicly eligible.",
        binary=True,
        errors=(404,),
    )
    def get(self, request: Request, slug: str, media_id: UUID) -> FileResponse:
        products = selectors.public_products().filter(slug=slug)
        return deliver(
            get_object_or_404(
                selectors.public_media(), product__in=products, pk=media_id
            )
        )


class StaffCategoriesView(StaffView):
    @documented(
        "List staff categories",
        "Lists catalog category records with an optional archived filter.",
        fields.StaffCategory,
        staff=True,
        query=fields.RecordQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request: Request) -> Response:
        rows = visible_rows(
            Category.objects.order_by("display_order", "id"),
            validated(fields.RecordQuery, request.query_params),
        )
        return page(request, rows, fields.StaffCategory)

    @documented(
        "Create a category",
        "Reserves the canonical slug and creates a category.",
        fields.StaffCategory,
        request=fields.CategoryCreate,
        staff=True,
        code=201,
        errors=(409,),
    )
    def post(self, request: Request) -> Response:
        return payload(
            fields.StaffCategory,
            catalog.create_category(
                request.auth, validated(fields.CategoryCreate, request.data)
            ),
            code=201,
        )


class StaffCategoryView(StaffView):
    @documented(
        "Get a staff category",
        "Returns category metadata and its current revision.",
        fields.StaffCategory,
        staff=True,
        errors=(404,),
    )
    def get(self, request: Request, category_id: UUID) -> Response:
        return payload(
            fields.StaffCategory, get_object_or_404(Category, pk=category_id)
        )

    @documented(
        "Update a category",
        "Updates category metadata under the expected revision.",
        fields.StaffCategory,
        staff=True,
        request=fields.CategoryEdit,
        errors=(404, 409),
    )
    def patch(self, request: Request, category_id: UUID) -> Response:
        values = validated(fields.CategoryEdit, request.data)
        return payload(
            fields.StaffCategory,
            catalog.change_category(
                request.auth, category_id, values.pop("expected_revision"), values
            ),
        )


class ArchiveCategoryView(StaffView):
    write_roles = OWNER

    @documented(
        "Archive a category",
        "Archives a category when no non-archived product references it.",
        fields.StaffCategory,
        staff=True,
        request=fields.Decision,
        errors=(404, 409),
    )
    def post(self, request: Request, category_id: UUID) -> Response:
        return payload(
            fields.StaffCategory,
            catalog.archive_category(
                request.auth, category_id, **validated(fields.Decision, request.data)
            ),
        )


class StaffProductsView(StaffView):
    @documented(
        "List staff products",
        "Lists internal catalog records by category or publication status.",
        fields.StaffProduct,
        staff=True,
        query=fields.StaffProductQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request: Request) -> Response:
        filters = validated(fields.StaffProductQuery, request.query_params)
        queryset = visible_rows(
            Product.objects.prefetch_related("categories").order_by(
                "-updated_at", "id"
            ),
            filters,
        )
        if "status" in filters:
            queryset = queryset.filter(status=filters["status"])
        if "category" in filters:
            queryset = queryset.filter(categories__slug=filters["category"])
        return page(request, queryset, fields.StaffProduct)

    @documented(
        "Create a draft product",
        "Creates a product with a reserved slug and optional category links.",
        fields.StaffProduct,
        staff=True,
        request=fields.ProductCreate,
        code=201,
        errors=(409,),
    )
    def post(self, request: Request) -> Response:
        return payload(
            fields.StaffProduct,
            catalog.create_product(
                request.auth, validated(fields.ProductCreate, request.data)
            ),
            code=201,
        )


class StaffProductView(StaffView):
    @documented(
        "Get a staff product",
        "Returns internal catalog metadata and the revision used for writes.",
        fields.StaffProduct,
        staff=True,
        errors=(404,),
    )
    def get(self, request: Request, product_id: UUID) -> Response:
        return payload(fields.StaffProduct, get_object_or_404(Product, pk=product_id))

    @documented(
        "Update a draft product",
        "Updates editable fields and category assignments for the expected revision.",
        fields.StaffProduct,
        staff=True,
        request=fields.ProductEdit,
        errors=(404, 409),
    )
    def patch(self, request: Request, product_id: UUID) -> Response:
        values = validated(fields.ProductEdit, request.data)
        return payload(
            fields.StaffProduct,
            catalog.change_product(
                request.auth, product_id, values.pop("expected_revision"), values
            ),
        )


class ProductTransitionView(StaffView):
    def change(
        self,
        request: Request,
        product_id: UUID,
        action: publication.Action,
        serializer_class,
    ) -> Response:
        values = validated(serializer_class, request.data)
        return payload(
            fields.StaffProduct,
            publication.transition(request.auth, product_id, action, **values),
        )


class SubmitProductView(ProductTransitionView):
    @documented(
        "Submit a draft for review",
        "Validates the current draft and freezes the explicit approved food-profile version.",
        fields.StaffProduct,
        staff=True,
        request=fields.PublicationRevision,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID) -> Response:
        return self.change(
            request, product_id, publication.Action.SUBMIT, fields.PublicationRevision
        )


class PublishProductView(ProductTransitionView):
    write_roles = OWNER

    @documented(
        "Approve and publish a catalog product",
        "Publishes the reviewed food-profile binding. Commercial release remains disabled pending explicit release approval.",
        fields.StaffProduct,
        staff=True,
        request=fields.PublicationRevision,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID) -> Response:
        return self.change(
            request, product_id, publication.Action.PUBLISH, fields.PublicationRevision
        )


class ReturnProductView(ProductTransitionView):
    write_roles = OWNER

    @documented(
        "Return a product to draft",
        "Ends review and records the reason.",
        fields.StaffProduct,
        staff=True,
        request=fields.Decision,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID) -> Response:
        return self.change(
            request, product_id, publication.Action.RETURN, fields.Decision
        )


class WithdrawProductView(ProductTransitionView):
    write_roles = OWNER

    @documented(
        "Withdraw a product from public browsing",
        "Returns the product to draft and removes its public media immediately.",
        fields.StaffProduct,
        staff=True,
        request=fields.Decision,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID) -> Response:
        return self.change(
            request, product_id, publication.Action.WITHDRAW, fields.Decision
        )


class ArchiveProductView(ProductTransitionView):
    write_roles = OWNER

    @documented(
        "Archive a product",
        "Retains identifiers, variants, media records, and audit history.",
        fields.StaffProduct,
        staff=True,
        request=fields.Decision,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID) -> Response:
        return self.change(
            request, product_id, publication.Action.ARCHIVE, fields.Decision
        )


class StaffVariantsView(StaffView):
    @documented(
        "List staff variants",
        "Lists variants for a product with optional archived records.",
        fields.StaffVariant,
        staff=True,
        query=fields.RecordQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request: Request, product_id: UUID) -> Response:
        product = get_object_or_404(Product, pk=product_id)
        rows = visible_rows(
            product.variants.order_by("id"),
            validated(fields.RecordQuery, request.query_params),
        )
        return page(request, rows, fields.StaffVariant)

    @documented(
        "Create a product variant",
        "Reserves a global SKU for an exact weight and a packaging type.",
        fields.StaffVariant,
        staff=True,
        request=fields.VariantCreate,
        code=201,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID) -> Response:
        values = variant_values(validated(fields.VariantCreate, request.data))
        return payload(
            fields.StaffVariant,
            catalog.create_variant(
                request.auth, product_id, values.pop("expected_revision"), values
            ),
            code=201,
        )


class StaffVariantView(StaffView):
    @documented(
        "Get a staff variant",
        "Returns variant metadata and the current product revision.",
        fields.StaffVariant,
        staff=True,
        errors=(404,),
    )
    def get(self, request: Request, product_id: UUID, variant_id: UUID) -> Response:
        product = get_object_or_404(Product, pk=product_id)
        return payload(
            fields.StaffVariant, get_object_or_404(product.variants, pk=variant_id)
        )

    @documented(
        "Update a draft product variant",
        "Updates mutable fields. Weight and packaging freeze after first publication.",
        fields.StaffVariant,
        staff=True,
        request=fields.VariantEdit,
        errors=(404, 409),
    )
    def patch(self, request: Request, product_id: UUID, variant_id: UUID) -> Response:
        values = variant_values(validated(fields.VariantEdit, request.data))
        return payload(
            fields.StaffVariant,
            catalog.change_variant(
                request.auth,
                product_id,
                variant_id,
                values.pop("expected_revision"),
                values,
            ),
        )


class ArchiveVariantView(StaffView):
    write_roles = OWNER

    @documented(
        "Archive a product variant",
        "Retains the SKU and archives its variant-specific images. General images remain attached to the product.",
        fields.StaffVariant,
        staff=True,
        request=fields.Decision,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID, variant_id: UUID) -> Response:
        return payload(
            fields.StaffVariant,
            catalog.archive_variant(
                request.auth,
                product_id,
                variant_id,
                **validated(fields.Decision, request.data),
            ),
        )


class StaffMediaView(StaffView):
    parser_classes = [MultiPartParser]

    def initialize_request(self, request, *args, **kwargs):
        if request.method == "POST":
            request.upload_handlers.insert(0, media.CatalogUploadLimit(request))
        return super().initialize_request(request, *args, **kwargs)

    @documented(
        "List staff product images",
        "Lists general and variant-specific images, optionally including archived records.",
        fields.StaffMedia,
        staff=True,
        query=fields.RecordQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request: Request, product_id: UUID) -> Response:
        product = get_object_or_404(Product, pk=product_id)
        rows = visible_rows(
            product.media.order_by("display_order", "id"),
            validated(fields.RecordQuery, request.query_params),
        )
        return page(request, rows, fields.StaffMedia)

    @documented(
        "Upload a catalog image",
        "Uploads a validated single-frame image with alt text. Optional variant_id must belong to the product.",
        fields.StaffMedia,
        staff=True,
        request=fields.ImageUpload,
        code=201,
        errors=(404, 409, 413),
    )
    def post(self, request: Request, product_id: UUID) -> Response:
        values = validated(fields.ImageUpload, request.data)
        image = media.decode_image(values.pop("file"))
        return payload(
            fields.StaffMedia,
            media.upload(request.auth, product_id, image=image, **values),
            code=201,
        )


class StaffMediaDetailView(StaffView):
    @documented(
        "Get staff image metadata",
        "Returns image metadata and its protected preview URL.",
        fields.StaffMedia,
        staff=True,
        errors=(404,),
    )
    def get(self, request: Request, product_id: UUID, media_id: UUID) -> Response:
        image = get_object_or_404(
            ProductMedia.objects.select_related("product"),
            product_id=product_id,
            pk=media_id,
        )
        return payload(fields.StaffMedia, image)

    @documented(
        "Update a draft product image",
        "Updates alt text, order, or association. Null variant_id makes the image general.",
        fields.StaffMedia,
        staff=True,
        request=fields.ImageEdit,
        errors=(404, 409),
    )
    def patch(self, request: Request, product_id: UUID, media_id: UUID) -> Response:
        values = validated(fields.ImageEdit, request.data)
        return payload(
            fields.StaffMedia,
            media.change_media(
                request.auth,
                product_id,
                media_id,
                values.pop("expected_revision"),
                values,
            ),
        )


class PrimaryMediaView(StaffView):
    @documented(
        "Select the primary image",
        "Sets the primary in the general gallery or the associated variant gallery.",
        fields.StaffMedia,
        staff=True,
        request=fields.Revision,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID, media_id: UUID) -> Response:
        return payload(
            fields.StaffMedia,
            media.make_primary(
                request.auth,
                product_id,
                media_id,
                **validated(fields.Revision, request.data),
            ),
        )


class ArchiveMediaView(StaffView):
    write_roles = OWNER

    @documented(
        "Archive a catalog image",
        "Keeps the image record for audit and removes it from public delivery.",
        fields.StaffMedia,
        staff=True,
        request=fields.Decision,
        errors=(404, 409),
    )
    def post(self, request: Request, product_id: UUID, media_id: UUID) -> Response:
        return payload(
            fields.StaffMedia,
            media.archive_media(
                request.auth,
                product_id,
                media_id,
                **validated(fields.Decision, request.data),
            ),
        )


class StaffMediaContentView(StaffView):
    content_negotiation_class = ImageNegotiation

    @documented(
        "Preview a staff catalog image",
        "Serves private image bytes to authorized staff under their existing MFA session.",
        staff=True,
        binary=True,
        errors=(404,),
    )
    def get(self, request: Request, product_id: UUID, media_id: UUID) -> FileResponse:
        image = get_object_or_404(ProductMedia, product_id=product_id, pk=media_id)
        return deliver(image)


class AuditView(StaffView):
    read_roles = AUDIT

    @documented(
        "List catalog audit events",
        "Lists catalog changes with optional subject, action and bounded time filters.",
        fields.AuditEvent,
        staff=True,
        query=fields.AuditQuery,
        paginated=True,
        errors=(404,),
    )
    def get(self, request: Request) -> Response:
        filters = validated(fields.AuditQuery, request.query_params)
        filters.pop("page", None)
        if "since" in filters:
            filters["occurred_at__gte"] = filters.pop("since")
            filters["occurred_at__lte"] = filters.pop("until")
        rows = CatalogAuditEvent.objects.filter(**filters).order_by(
            "-occurred_at", "-id"
        )
        return page(request, rows, fields.AuditEvent)

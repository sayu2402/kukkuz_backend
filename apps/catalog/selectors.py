from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank
from django.db.models import Exists, OuterRef, Q, QuerySet

from .models import SEARCH_VECTOR, Category, Product, ProductMedia, ProductVariant

ORDERINGS = {
    "name": ("name", "id"),
    "-name": ("-name", "id"),
    "newest": ("-published_at", "id"),
}


def active_variants() -> QuerySet[ProductVariant]:
    return ProductVariant.objects.filter(archived_at__isnull=True)


def public_products() -> QuerySet[Product]:
    # Stage 3B supplies the production approval predicate.
    if not settings.CATALOG_SYNTHETIC_PUBLICATION:
        return Product.objects.none()
    return Product.objects.filter(
        Exists(active_variants().filter(product_id=OuterRef("pk"))),
        Exists(
            Category.objects.filter(products=OuterRef("pk"), archived_at__isnull=True)
        ),
        Exists(
            public_media().filter(
                product_id=OuterRef("pk"), variant__isnull=True, is_primary=True
            )
        ),
        status=Product.State.PUBLISHED,
    )


def public_categories() -> QuerySet[Category]:
    return Category.objects.filter(
        Exists(public_products().filter(categories=OuterRef("pk"))),
        archived_at__isnull=True,
    ).order_by("display_order", "id")


def public_media() -> QuerySet[ProductMedia]:
    return ProductMedia.objects.filter(
        Q(variant__isnull=True) | Q(variant__archived_at__isnull=True),
        archived_at__isnull=True,
    ).order_by("display_order", "id")


def general_gallery(product: Product) -> list[ProductMedia]:
    if hasattr(product, "general_images"):
        return product.general_images
    return list(public_media().filter(product=product, variant__isnull=True))


def variant_gallery(variant: ProductVariant) -> list[ProductMedia]:
    if hasattr(variant, "variant_images") and hasattr(
        variant.product, "general_images"
    ):
        return [*variant.variant_images, *variant.product.general_images]
    specific = public_media().filter(product=variant.product, variant=variant)
    return [*specific, *general_gallery(variant.product)]


def product_list(filters: dict) -> QuerySet[Product]:
    queryset = public_products()
    if "category" in filters:
        queryset = queryset.filter(
            categories__slug=filters["category"], categories__archived_at__isnull=True
        )

    variants = active_variants().filter(product_id=OuterRef("pk"))
    weights = {
        f"net_weight_mg__{comparison}": int(filters[name] * 1000)
        for name, comparison in (("min_weight_g", "gte"), ("max_weight_g", "lte"))
        if name in filters
    }
    if "sku" in filters:
        weights["sku"] = filters["sku"]
    if weights:
        queryset = queryset.filter(Exists(variants.filter(**weights)))

    query = filters.get("q")
    ordering = filters.get("ordering", "relevance" if query else "newest")
    if query:
        search = SearchQuery(query, config="simple", search_type="plain")
        queryset = queryset.alias(document=SEARCH_VECTOR).filter(document=search)
        if ordering == "relevance":
            return queryset.alias(rank=SearchRank(SEARCH_VECTOR, search)).order_by(
                "-rank", "-published_at", "id"
            )
    return queryset.order_by(*ORDERINGS[ordering])

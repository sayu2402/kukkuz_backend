from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank
from django.db.models import Exists, F, OuterRef, Q, QuerySet
from django.db.models.functions import Now

from apps.food_profiles.models import FoodProfileVersion, VariantLabel
from apps.food_profiles.services import CHECKLIST

from .models import SEARCH_VECTOR, Category, Product, ProductMedia, ProductVariant

ORDERINGS = {
    "name": ("name", "id"),
    "-name": ("-name", "id"),
    "newest": ("-published_at", "id"),
}


def active_variants() -> QuerySet[ProductVariant]:
    return ProductVariant.objects.filter(archived_at__isnull=True)


def public_products(at=None) -> QuerySet[Product]:
    modes = []
    if settings.CATALOG_SYNTHETIC_PUBLICATION:
        modes.append(True)
    if settings.CATALOG_COMMERCIAL_PUBLICATION:
        modes.append(False)
    if not modes:
        return Product.objects.none()
    covered = VariantLabel.objects.filter(
        variant_id=OuterRef("pk"),
        version_id=OuterRef(OuterRef("food_profile_version_id")),
    ).filter(
        Q(panel__isnull=True, version__synthetic=True)
        | Q(
            panel__isnull=False,
            panel__archived_at__isnull=True,
            panel__variant_id=F("variant_id"),
        )
    )
    return Product.objects.filter(
        Exists(active_variants().filter(product_id=OuterRef("pk"))),
        ~Exists(
            active_variants().filter(product_id=OuterRef("pk")).filter(~Exists(covered))
        ),
        Exists(
            Category.objects.filter(products=OuterRef("pk"), archived_at__isnull=True)
        ),
        Exists(
            public_media().filter(
                product_id=OuterRef("pk"), variant__isnull=True, is_primary=True
            )
        ),
        status=Product.State.PUBLISHED,
        food_profile_version__profile_id=F("pk"),
        food_profile_version__synthetic__in=modes,
        food_profile_version__state=FoodProfileVersion.State.APPROVED,
        food_profile_version__valid_until__gt=at if at is not None else Now(),
        food_profile_version__checklist=CHECKLIST,
        food_profile_version__reviewed_scope_revision=F("food_scope_revision"),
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


def eligible_media() -> QuerySet[ProductMedia]:
    return public_media().filter(product__in=public_products())


def general_gallery(product: Product) -> list[ProductMedia]:
    if hasattr(product, "general_images"):
        return product.general_images
    return list(eligible_media().filter(product=product, variant__isnull=True))


def variant_gallery(variant: ProductVariant) -> list[ProductMedia]:
    if hasattr(variant, "variant_images") and hasattr(
        variant.product, "general_images"
    ):
        return [*variant.variant_images, *variant.product.general_images]
    specific = eligible_media().filter(product=variant.product, variant=variant)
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

from django.urls import path

from . import food_views, views

public_patterns = [
    path("categories/", views.PublicCategoriesView.as_view(), name="categories"),
    path(
        "categories/<slug:slug>/", views.PublicCategoryView.as_view(), name="category"
    ),
    path("products/", views.PublicProductsView.as_view(), name="products"),
    path("products/<slug:slug>/", views.PublicProductView.as_view(), name="product"),
    path(
        "products/<slug:slug>/variants/",
        views.PublicVariantsView.as_view(),
        name="variants",
    ),
    path(
        "products/<slug:slug>/variants/<uuid:variant_id>/",
        views.PublicVariantView.as_view(),
        name="variant",
    ),
    path(
        "products/<slug:slug>/media/<uuid:media_id>/content/",
        views.PublicMediaContentView.as_view(),
        name="media-content",
    ),
] + food_views.public_patterns

staff_patterns = [
    path("categories/", views.StaffCategoriesView.as_view(), name="categories"),
    path(
        "categories/<uuid:category_id>/",
        views.StaffCategoryView.as_view(),
        name="category",
    ),
    path(
        "categories/<uuid:category_id>/archive/",
        views.ArchiveCategoryView.as_view(),
        name="archive-category",
    ),
    path("products/", views.StaffProductsView.as_view(), name="products"),
    path(
        "products/<uuid:product_id>/", views.StaffProductView.as_view(), name="product"
    ),
    path(
        "products/<uuid:product_id>/submit/",
        views.SubmitProductView.as_view(),
        name="submit",
    ),
    path(
        "products/<uuid:product_id>/publish/",
        views.PublishProductView.as_view(),
        name="publish",
    ),
    path(
        "products/<uuid:product_id>/return/",
        views.ReturnProductView.as_view(),
        name="return",
    ),
    path(
        "products/<uuid:product_id>/withdraw/",
        views.WithdrawProductView.as_view(),
        name="withdraw",
    ),
    path(
        "products/<uuid:product_id>/archive/",
        views.ArchiveProductView.as_view(),
        name="archive-product",
    ),
    path(
        "products/<uuid:product_id>/variants/",
        views.StaffVariantsView.as_view(),
        name="variants",
    ),
    path(
        "products/<uuid:product_id>/variants/<uuid:variant_id>/",
        views.StaffVariantView.as_view(),
        name="variant",
    ),
    path(
        "products/<uuid:product_id>/variants/<uuid:variant_id>/archive/",
        views.ArchiveVariantView.as_view(),
        name="archive-variant",
    ),
    path(
        "products/<uuid:product_id>/media/",
        views.StaffMediaView.as_view(),
        name="media",
    ),
    path(
        "products/<uuid:product_id>/media/<uuid:media_id>/",
        views.StaffMediaDetailView.as_view(),
        name="media-detail",
    ),
    path(
        "products/<uuid:product_id>/media/<uuid:media_id>/make-primary/",
        views.PrimaryMediaView.as_view(),
        name="primary-media",
    ),
    path(
        "products/<uuid:product_id>/media/<uuid:media_id>/archive/",
        views.ArchiveMediaView.as_view(),
        name="archive-media",
    ),
    path(
        "products/<uuid:product_id>/media/<uuid:media_id>/content/",
        views.StaffMediaContentView.as_view(),
        name="media-content",
    ),
    path("audit/", views.AuditView.as_view(), name="audit"),
] + food_views.staff_patterns

from django.urls import include, path

from apps.catalog.urls import public_patterns, staff_patterns

from .api_docs import api_docs_only, schema, swagger, swagger_asset
from .health import live, ready

urlpatterns = [
    path("api/v1/", include("apps.commerce.quote_api")),
    path("api/v1/auth/", include("apps.accounts.urls")),
    path("api/v1/catalog/", include((public_patterns, "catalog-public"))),
    path("api/v1/staff/catalog/", include((staff_patterns, "catalog-staff"))),
    path(
        "api/v1/staff/inventory/", include(("apps.inventory.urls", "staff-inventory"))
    ),
    path("api/v1/staff/commerce/", include("apps.commerce.api")),
    path("api/v1/staff/commerce/", include("apps.commerce.pricing_api")),
    path("api/v1/staff/recalls/", include("apps.recalls.api")),
    path("api/v1/staff/", include("apps.staff.urls")),
    path("api/v1/health/live/", live, name="health-live"),
    path("api/v1/health/ready/", ready, name="health-ready"),
    path("api/v1/schema/", api_docs_only(schema), name="schema"),
    path("api/v1/docs/", api_docs_only(swagger), name="swagger"),
    path(
        "api-docs-assets/drf_spectacular_sidecar/swagger-ui-dist/<str:filename>",
        api_docs_only(swagger_asset),
        name="swagger-asset",
    ),
]

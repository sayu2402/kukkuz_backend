from django.urls import include, path

from .api_docs import api_docs_only, schema, swagger, swagger_asset
from .health import live, ready

urlpatterns = [
    path("api/v1/auth/", include("apps.accounts.urls")),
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

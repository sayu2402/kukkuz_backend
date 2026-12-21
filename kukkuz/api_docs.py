from collections.abc import Callable
from functools import wraps

from django.conf import settings
from django.contrib.staticfiles.views import serve
from django.http import HttpRequest, HttpResponse, HttpResponseNotFound
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_safe
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerSplitView

SWAGGER_FILES = {
    "favicon-32x32.png",
    "swagger-ui.css",
    "swagger-ui-bundle.js",
    "swagger-ui-standalone-preset.js",
}


def api_docs_only(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    @wraps(view)
    def guarded(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if not settings.API_DOCS_ENABLED:
            return HttpResponseNotFound()
        response = view(request, *args, **kwargs)
        add_never_cache_headers(response)
        response["X-Robots-Tag"] = "noindex"
        return response

    return guarded


@require_safe
def swagger_asset(request: HttpRequest, filename: str) -> HttpResponse:
    if filename not in SWAGGER_FILES:
        return HttpResponseNotFound()
    return serve(
        request, f"drf_spectacular_sidecar/swagger-ui-dist/{filename}", insecure=True
    )


schema = SpectacularAPIView.as_view()
swagger = SpectacularSwaggerSplitView.as_view(
    url_name="schema", template_name_js="kukkuz/swagger_ui.js"
)

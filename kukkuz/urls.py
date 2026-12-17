from django.urls import path
from drf_spectacular.views import SpectacularAPIView

from .health import live, ready


urlpatterns = [
    path("api/v1/health/live/", live, name="health-live"),
    path("api/v1/health/ready/", ready, name="health-ready"),
    path("api/v1/schema/", SpectacularAPIView.as_view(), name="schema"),
]

from django.contrib.staticfiles.views import serve
from django.urls import include, path

urlpatterns = [
    path("static/<path:path>", serve, {"insecure": True}),
    path("", include("jobs.urls")),
]

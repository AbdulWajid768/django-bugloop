from django.contrib import admin
from django.shortcuts import render
from django.urls import include, path


def home(request):
    return render(request, "home.html")


def checkout(request):
    basket = {"items": []}
    return basket["total"]


urlpatterns = [
    path("", home),
    path("checkout/", checkout),
    path("bugs/", include("bugloop.urls")),
    path("admin/", admin.site.urls),
]
handler500 = "bugloop.views.server_error"

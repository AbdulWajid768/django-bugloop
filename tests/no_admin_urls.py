from django.urls import include, path

urlpatterns = [path("bugs/", include("bugloop.urls"))]

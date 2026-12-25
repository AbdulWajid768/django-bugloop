from django.contrib import admin
from django.contrib.auth.models import Group, User
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import include, path
from rest_framework.response import Response
from rest_framework.views import APIView

import bugloop


def page(request):
    """A page with a strict Content Security Policy and things to hide."""
    nonce = "testnonce"
    response = render(request, "page.html", {"csp_nonce": nonce})
    capture = "style-src-attr 'unsafe-inline'; " if "capture" in request.GET else ""
    response["Content-Security-Policy"] = capture + (
        f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
        "connect-src 'self'; img-src 'self' data:; form-action 'self'; frame-src 'self'"
    )
    return response


def plain(request):
    """The same page without a Content Security Policy."""
    return render(request, "page.html")


def ok(request):
    return HttpResponse("ok")


def boom(request):
    Group.objects.create(name="rolled back")
    raise ValueError("Something broke")


async def async_boom(request):
    raise ValueError("Something broke")


def new_user_boom(request):
    """Fails after creating the very user it is logged in as."""
    request.user = User.objects.create_user("fresh")
    raise ValueError("Something broke")


def chained(request):
    try:
        {}["missing"]
    except KeyError as error:
        raise RuntimeError("Lookup failed") from error


def secrets(request, token):
    password = "hunter2-in-source"  # noqa: F841
    raise ValueError(
        "password=hunter2-in-message Authorization: Bearer abcdef123456 "
        "at https://user:hunter2-in-url@example.com/x?key=hunter2-in-query"
    )


class ApiBoom(APIView):
    def get(self, request):
        Group.objects.create(name="rolled back")
        raise ValueError("Something broke")


class ApiHandled(APIView):
    """A project whose own handler answers every error."""

    def get_exception_handler(self):
        def handler(exc, context):
            from rest_framework.views import set_rollback

            bugloop.capture_exception(exc, context["request"])
            set_rollback()
            return Response({"detail": "error"}, status=500)

        return handler

    def get(self, request):
        raise ValueError("Something broke")


urlpatterns = [
    path("page/", page),
    path("plain/", plain),
    path("ok/", ok),
    path("boom/", boom),
    path("async-boom/", async_boom),
    path("new-user-boom/", new_user_boom),
    path("chained/", chained),
    path("secrets/<str:token>/", secrets),
    path("api/boom/", ApiBoom.as_view()),
    path("api/handled/", ApiHandled.as_view()),
    path("bugs/", include("bugloop.urls")),
    path("admin/", admin.site.urls),
]
handler500 = "bugloop.views.server_error"

"""Identify reporters with the project's own REST framework authentication.

BUGLOOP = {"AUTHENTICATE": "bugloop.contrib.drf.authenticate"}
"""

from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework.settings import api_settings

from ..auth import CsrfFailed, InvalidCredentials


def authenticate(request):
    authenticators = [cls() for cls in api_settings.DEFAULT_AUTHENTICATION_CLASSES]
    try:
        user = Request(request, authenticators=authenticators).user
    except exceptions.PermissionDenied as error:  # SessionAuthentication's CSRF check
        raise CsrfFailed(str(error)) from error
    except exceptions.APIException as error:
        raise InvalidCredentials(str(error)) from error
    return user if user is not None and user.is_authenticated else None

"""Work out who is sending a report.

``BUGLOOP["AUTHENTICATE"]`` replaces ``session_user``. It takes the request and
returns a user or None, and raises one of the errors below.
"""

from __future__ import annotations

from django.middleware.csrf import CsrfViewMiddleware

from . import conf


class InvalidCredentials(Exception):
    """Credentials were sent, but they are wrong or have expired."""


class CsrfFailed(Exception):
    """A session user's request carried no valid CSRF token."""


class _CsrfCheck(CsrfViewMiddleware):
    def _reject(self, request, reason):
        return reason


def check_csrf(request) -> None:
    check = _CsrfCheck(lambda request: None)
    check.process_request(request)
    reason = check.process_view(request, None, (), {})
    if reason:
        raise CsrfFailed(reason)


def session_user(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None  # a guest has no session to abuse, so needs no token
    check_csrf(request)
    return user


def get_user(request):
    return (conf.get_callable("AUTHENTICATE") or session_user)(request)

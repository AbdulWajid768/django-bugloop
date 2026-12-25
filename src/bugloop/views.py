from __future__ import annotations

import functools
import logging
from urllib.parse import urlsplit

from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import (
    BadRequest,
    RequestDataTooBig,
    SuspiciousOperation,
)
from django.http import FileResponse, Http404, HttpResponseServerError, JsonResponse
from django.http.multipartparser import MultiPartParserError
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import select_template
from django.templatetags.static import static
from django.utils.translation import gettext as _
from django.views import defaults
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect, requires_csrf_token
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import auth, conf, ratelimit, services, widget_text
from .models import Attachment, Message, Report
from .scrub import scrub_text
from .tokens import make_token, read_token, tracking_url
from .validation import MAX_TEXT, Invalid, TooLarge, clean_report

logger = logging.getLogger("bugloop")

MIN_FILL_MS = 1500
TRAP_FIELD = "website"


def _wants_html(request) -> bool:
    """A plain form post, as opposed to the widget."""
    return "text/html" in request.headers.get("Accept", "")


# Reporting


def _same_origin(request) -> bool:
    site = request.headers.get("Sec-Fetch-Site")
    if site:
        return site == "same-origin"
    origin = request.headers.get("Origin")
    return not origin or urlsplit(origin).netloc == request.get_host()


@login_not_required
@never_cache
@require_GET
def config(request):
    """What the widget needs to know, fetched when it opens so pages can be cached."""
    try:
        user = auth.get_user(request)
    except (auth.InvalidCredentials, auth.CsrfFailed):
        user = None
    data = {
        "signed_in": user is not None,
        "allowed": user is not None or conf.get("ALLOW_GUESTS"),
        "screenshots": conf.get("SCREENSHOTS"),
        "max_files": conf.get("MAX_FILES"),
        "max_file_mb": conf.get("MAX_FILE_MB"),
        "max_text": MAX_TEXT,
        "capture_url": static("bugloop/vendor/modern-screenshot.js"),
        "text": widget_text.strings(),
    }
    if _same_origin(request):
        data["csrf_token"] = get_token(request)
    return JsonResponse(data)


def _error(request, status: int, code: str, message: str, fields=None, retry_after=None):
    if _wants_html(request):
        try:
            values = request.POST
        except Exception:
            values = {}
        response = render(
            request,
            "bugloop/report_form.html",
            {"message": message, "fields": fields or {}, "values": values},
            status=status,
        )
    else:
        response = JsonResponse(
            {"error": {"code": code, "message": message, "fields": fields or {}}}, status=status
        )
    if retry_after:
        response["Retry-After"] = str(retry_after)
    return response


def _too_large(request):
    message = _("The images are too large. Each can be up to %(size)s MB.") % {
        "size": conf.get("MAX_FILE_MB")
    }
    return _error(request, 413, "too_large", message)


@login_not_required
@csrf_exempt  # auth.get_user checks the token whenever a session is used
@never_cache
@require_POST
def create_report(request):
    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        length = 0
    if length > (conf.get("MAX_FILES") * conf.get("MAX_FILE_MB") + 1) * 1024 * 1024:
        return _too_large(request)
    try:
        post, uploads = request.POST, request.FILES.getlist("files")
    except RequestDataTooBig:
        return _too_large(request)
    except (MultiPartParserError, SuspiciousOperation, BadRequest):
        return _error(request, 400, "invalid", _("The report could not be read."))

    try:
        user = auth.get_user(request)
    except auth.InvalidCredentials:
        return _error(request, 401, "invalid_credentials", _("Please sign in again."))
    except auth.CsrfFailed:
        return _error(
            request, 403, "csrf", _("This page has expired. Please reload it and try again.")
        )
    if user is None and not conf.get("ALLOW_GUESTS"):
        return _error(request, 403, "guests_not_allowed", _("Please sign in to send a report."))

    # A person leaves the hidden field empty and needs more than a moment.
    elapsed = post.get("elapsed_ms", "")
    if post.get(TRAP_FIELD) or (elapsed.isdecimal() and int(elapsed[:12]) < MIN_FILL_MS):
        return _error(
            request, 400, "rejected", _("The report could not be sent. Please try again.")
        )

    try:
        cleaned = clean_report(post, uploads, user)
    except TooLarge:
        return _too_large(request)
    except Invalid as error:
        message = " ".join(error.fields.values())
        return _error(request, 400, "invalid", message, error.fields)

    if user is not None:
        allowed, wait = ratelimit.allow("user", str(user.pk))
    else:
        allowed, wait = ratelimit.allow_guest(request)
    if not allowed:
        message = _("Too many reports were sent. Please try again later.")
        return _error(request, 429, "rate_limited", message, retry_after=wait)

    try:
        report = services.create_report(**cleaned)
    except Exception:  # storage backends raise all kinds of errors
        if not cleaned["files"]:
            raise
        # The words matter more than the picture.
        logger.exception("Bugloop could not store an image; saving the report without it")
        report = services.create_report(**{**cleaned, "files": []})

    if _wants_html(request):
        return redirect("bugloop:track", make_token(report))
    url = tracking_url(report)
    return JsonResponse({"reference": report.reference, "tracking_url": url}, status=201)


# Tracking page


def _tracking(view):
    """Look the report up, and keep the secret link out of caches and referrers."""

    @functools.wraps(view)
    @never_cache
    @csrf_protect
    def wrapper(request, token):
        report = read_token(token)
        if report is None:
            raise Http404("Unknown tracking link")
        response = view(request, token, report)
        # Not "no-referrer": Django's CSRF check needs an origin on form posts.
        response["Referrer-Policy"] = "same-origin"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    return wrapper


def _page(request, token, report, *, error="", draft="", status=200):
    kinds = Message.Kind
    return render(
        request,
        "bugloop/track.html",
        {
            "report": report,
            "token": token,
            "messages_": report.messages.filter(kind__in=[kinds.PUBLIC, kinds.REPORTER]),
            "can_reply": report.status != Report.Status.CLOSED,
            "waiting": report.status == Report.Status.RESOLVED,
            "can_reopen": services.can_change(report, Report.Status.IN_PROGRESS, services.REPORTER)
            and report.status == Report.Status.CLOSED,
            "error": error,
            "draft": draft,
            "max_text": MAX_TEXT,
        },
        status=status,
    )


def _limited(request, token, report):
    allowed, wait = ratelimit.allow("tracking", str(report.pk))
    if allowed:
        return None
    response = _page(
        request,
        token,
        report,
        error=_("Too many messages were sent. Please try again later."),
        draft=request.POST.get("body", ""),
        status=429,
    )
    response["Retry-After"] = str(wait)
    return response


@login_not_required
@require_GET
@_tracking
def track(request, token, report):
    return _page(request, token, report)


@login_not_required
@require_POST
@_tracking
def reply(request, token, report):
    if limited := _limited(request, token, report):
        return limited
    body = scrub_text(request.POST.get("body", "").strip(), MAX_TEXT)
    if not body.strip():
        return _page(request, token, report, error=_("Please write a message."), status=400)
    try:
        services.reporter_reply(report, body)
    except services.InvalidChange:
        report.refresh_from_db()
        error = _("This report is closed.")
        return _page(request, token, report, error=error, draft=body, status=409)
    return redirect("bugloop:track", token)


@login_not_required
@require_POST
@_tracking
def answer(request, token, report):
    """The reporter's verdict on a fix. POST only: mail scanners open links."""
    if limited := _limited(request, token, report):
        return limited
    verdict = request.POST.get("fixed")
    body = scrub_text(request.POST.get("body", "").strip(), MAX_TEXT)
    target = {"yes": Report.Status.CLOSED, "no": Report.Status.IN_PROGRESS}.get(verdict)
    if target is None:
        return _page(request, token, report, error=_("Please choose an answer."), status=400)
    if report.status == Report.Status.NEEDS_INFO:  # not a verdict on a fix
        return _page(request, token, report, error=_("This report has changed."), status=409)
    try:
        services.change_status(report, target, by=services.REPORTER, message=body)
    except services.InvalidChange:
        report.refresh_from_db()
        error = _("This report has changed since you opened the page.")
        return _page(request, token, report, error=error, draft=body, status=409)
    return redirect("bugloop:track", token)


@login_not_required
@require_http_methods(["GET", "HEAD", "POST"])
@_tracking
def stop(request, token, report):
    if request.method == "POST":
        report.wants_updates = False
        report.save(update_fields=["wants_updates"])
    return render(request, "bugloop/stop.html", {"report": report, "token": token})


# Team


@never_cache
@require_GET
def attachment(request, pk):
    user = getattr(request, "user", None)
    if not (user and user.is_active and user.is_staff and user.has_perm("bugloop.view_report")):
        raise Http404  # do not reveal which IDs exist
    item = get_object_or_404(Attachment, pk=pk)
    try:
        file = item.file.open("rb")
    except OSError as error:
        raise Http404 from error
    response = FileResponse(file, content_type=item.content_type)
    response["Content-Disposition"] = (
        f'inline; filename="{pk}.{Attachment.TYPES[item.content_type]}"'
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


# The 500 page


@requires_csrf_token
def server_error(request, template_name="500.html"):
    """``handler500`` that lets the visitor report the error they just hit.

    Uses the project's own 500.html if there is one; ``{% bugloop_crash_form %}``
    puts the form in it. The template gets no request and no context processors,
    because those could need the database that may be the problem.
    """
    try:
        if not _wants_html(request) or not hasattr(request, "bugloop_id"):
            return defaults.server_error(request, template_name)
        template = select_template([template_name, "bugloop/500.html"])
        html = template.render(
            {
                "bugloop_id": str(request.bugloop_id),
                "bugloop_csrf_token": get_token(request),
                "bugloop_page_url": request.build_absolute_uri(),
            }
        )
        return HttpResponseServerError(html)
    except Exception:
        logger.exception("Bugloop could not show its error page")
    try:
        return defaults.server_error(request, template_name)
    except Exception:
        # The project's own 500.html is broken. Raising here would make every
        # middleware fail in turn, and store the same error once for each.
        return HttpResponseServerError(
            "<!doctype html><title>500</title><h1>Server Error (500)</h1>"
        )

"""Store server errors so that a report can be linked to them.

Everything here runs while a request is already failing. Nothing may raise, and
nothing may leave a database connection open that the request did not have.
"""

from __future__ import annotations

import functools
import hashlib
import linecache
import logging
import sys
import sysconfig
import traceback
import uuid

from django.db import IntegrityError, connections, router, transaction

from . import conf, ratelimit
from .scrub import scrub_source, scrub_text

logger = logging.getLogger("bugloop")

FULL_EVENTS_PER_HOUR = 20
EVENTS_PER_MINUTE = 300
MAX_CHAIN = 5
MAX_FRAMES = 50
CONTEXT_LINES = 2  # on each side of the failing line

_LIBRARY_PATHS = tuple(
    {sysconfig.get_path(name) for name in ("stdlib", "platstdlib", "purelib", "platlib")} - {None}
)


def _in_app(filename: str) -> bool:
    return not (
        filename.startswith("<")
        or "site-packages" in filename
        or "dist-packages" in filename
        or filename.startswith(_LIBRARY_PATHS)
    )


def _function_name(code) -> str:
    # "ReportView.get" rather than "get"; Python 3.10 only knows the latter.
    return getattr(code, "co_qualname", code.co_name)


def _type_name(exc: BaseException) -> str:
    cls = type(exc)
    module = "" if cls.__module__ == "builtins" else f"{cls.__module__}."
    return f"{module}{cls.__qualname__}"[:200]


def _message(exc: BaseException) -> str:
    try:
        return scrub_text(str(exc), 2000)
    except Exception:
        return "(the message could not be read)"


def _frames(exc: BaseException) -> list[dict]:
    frames = []
    for frame, line in traceback.walk_tb(exc.__traceback__):
        code = frame.f_code
        frames.append(
            {
                "file": code.co_filename,
                "line": line or 0,  # generated code can lack line numbers
                "function": _function_name(code),
                "module": frame.f_globals.get("__name__") or "",
                "in_app": _in_app(code.co_filename),
            }
        )
    if len(frames) > MAX_FRAMES:  # deep recursion: the two ends tell the story
        frames = frames[:10] + frames[10 - MAX_FRAMES :]
    for frame in frames:
        line = frame["line"]
        numbers = range(max(1, line - CONTEXT_LINES), line + CONTEXT_LINES + 1) if line else ()
        frame["source"] = [
            [number, scrub_source(text.rstrip())]
            for number in numbers
            if (text := linecache.getline(frame["file"], number))
        ]
    return frames


def _chain(exc: BaseException) -> list[dict]:
    """The error, then what caused it, in the order Python found them."""
    chain, seen, relation = [], set(), ""
    while exc is not None and id(exc) not in seen and len(chain) < MAX_CHAIN:
        seen.add(id(exc))
        chain.append(
            {
                "type": _type_name(exc),
                "message": _message(exc),
                "relation": relation,
                "frames": _frames(exc),
            }
        )
        if exc.__cause__ is not None:
            exc, relation = exc.__cause__, "cause"
        elif exc.__context__ is not None and not exc.__suppress_context__:
            exc, relation = exc.__context__, "context"
        else:
            exc = None
    return chain


def fingerprint(exc: BaseException) -> str:
    """Identify an error by type and place. Line numbers would split it on every edit."""
    places = [
        (
            frame.f_globals.get("__name__") or "",
            _function_name(frame.f_code),
            frame.f_code.co_filename,
        )
        for frame, _ in traceback.walk_tb(exc.__traceback__)
    ]
    ours = [place for place in places if _in_app(place[2])] or places[-1:]
    # Recursion repeats a frame a varying number of times.
    unique = list(dict.fromkeys((module, function) for module, function, _ in ours))
    text = "\n".join([_type_name(exc), *(f"{module}:{function}" for module, function in unique)])
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _user_id(request):
    try:
        user = getattr(request, "user", None)
        return user.pk if user is not None and user.is_authenticated else None
    except Exception:
        return None


def _describe(exc: BaseException, request) -> dict | None:
    """Everything to store about an error, or None when a storm is being cut short."""
    seen = ratelimit.count("storm", "all", 60)
    if seen > EVENTS_PER_MINUTE:
        if seen == EVENTS_PER_MINUTE + 1:
            logger.warning(
                "Bugloop is ignoring further errors for up to a minute (more than %s so far)",
                EVENTS_PER_MINUTE,
            )
        return None
    identity = fingerprint(exc)
    full = ratelimit.count("storm-same", identity, 3600) <= FULL_EVENTS_PER_HOUR
    match = getattr(request, "resolver_match", None)
    return {
        "request_id": getattr(request, "bugloop_id", None) or uuid.uuid4(),
        "fingerprint": identity,
        "exception_type": _type_name(exc),
        "message": _message(exc) if full else "",
        "frames": _chain(exc) if full else [],
        "method": (getattr(request, "method", None) or "")[:10],
        # The pattern, not the path: paths can hold identifiers and tokens.
        "route": (getattr(match, "route", None) or "")[:500],
        "user_id": _user_id(request),
        "release": str(conf.get("RELEASE") or "")[:100],
    }


def _save(values: dict) -> None:
    from .models import ErrorEvent

    alias = router.db_for_write(ErrorEvent)
    try:
        with transaction.atomic(using=alias):
            ErrorEvent.objects.using(alias).create(**values)
    except IntegrityError:
        if values["user_id"] is None:
            raise
        # The user was created by the very request that failed and rolled back.
        with transaction.atomic(using=alias):
            ErrorEvent.objects.using(alias).create(**{**values, "user_id": None})


def _never_raise(function):
    """Log failures, and close connections that ``function`` opened.

    Under ASGI Django reports errors from a worker thread with its own database
    connections, which the end of the request does not close.
    """

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        already_open = set()
        try:
            already_open = {
                c.alias for c in connections.all(initialized_only=True) if c.connection is not None
            }
            return function(*args, **kwargs)
        except Exception:
            logger.exception("Bugloop could not store a server error")
        finally:
            try:
                for connection in connections.all(initialized_only=True):
                    if connection.alias not in already_open and not connection.in_atomic_block:
                        connection.close()
            except Exception:
                logger.exception("Bugloop could not close a database connection")

    return wrapper


@_never_raise
def on_request_exception(sender=None, request=None, **kwargs):
    """Receiver for ``got_request_exception``.

    Django sends it with ``send()``, so an exception here would replace the
    site's own error page. By then an ATOMIC_REQUESTS view has rolled back.
    """
    exc = sys.exc_info()[1]
    if exc is None or not conf.get("CAPTURE_ERRORS"):
        return
    values = _describe(exc, request)
    if values:
        _save(values)


@_never_raise
def capture_exception(exc, request=None):
    if not conf.get("CAPTURE_ERRORS"):
        return
    request = getattr(request, "_request", request)  # unwrap REST framework's request
    values = _describe(exc, request)
    if not values:
        return
    pending = getattr(request, "_bugloop_pending", None)
    if pending is None:
        _save(values)
    else:
        # The view may still be inside a transaction that will be rolled back,
        # so the middleware saves this once the view is done.
        pending.append(values)


@_never_raise
def save_pending(request):
    pending, request._bugloop_pending = request._bugloop_pending, []
    for values in pending:
        _save(values)

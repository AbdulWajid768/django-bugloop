"""System checks that catch the common installation mistakes."""

from __future__ import annotations

from pathlib import Path

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register
from django.core.files.storage import FileSystemStorage
from django.urls import NoReverseMatch, reverse

from . import conf, ratelimit
from .storage import default_location, private_storage

MIDDLEWARE = "bugloop.middleware.BugloopMiddleware"


def _inside(child, parent) -> bool:
    return Path(child).resolve().is_relative_to(Path(parent).resolve())


@register(Tags.compatibility)
def check_settings(app_configs=None, **kwargs):
    found = []
    if MIDDLEWARE not in settings.MIDDLEWARE:
        found.append(
            Error(
                "Reports cannot be linked to errors without Bugloop's middleware.",
                hint=f"Add '{MIDDLEWARE}' as the first entry of MIDDLEWARE.",
                id="bugloop.E001",
            )
        )
    elif settings.MIDDLEWARE[0] != MIDDLEWARE:
        found.append(
            Warning(
                "Bugloop's middleware is not first, so errors in the middleware above it "
                "cannot be linked to reports.",
                hint=f"Move '{MIDDLEWARE}' to the top of MIDDLEWARE.",
                id="bugloop.W001",
            )
        )
    if not conf.base_url().startswith(("http://", "https://")):
        found.append(
            Error(
                "BUGLOOP['BASE_URL'] is not set, so links in emails would not work.",
                hint="Set it to the public address of this site, such as 'https://example.com'.",
                id="bugloop.E003",
            )
        )
    if isinstance(conf.get("NOTIFY_EMAILS"), str):
        found.append(
            Error(
                "BUGLOOP['NOTIFY_EMAILS'] is a string, not a list of addresses.",
                hint="Write ['team@example.com'], with brackets.",
                id="bugloop.E008",
            )
        )
    elif not conf.get("NOTIFY_EMAILS"):
        found.append(
            Warning(
                "BUGLOOP['NOTIFY_EMAILS'] is empty, so nobody hears about new reports.",
                id="bugloop.W002",
            )
        )
    unknown = sorted(set(conf.user_settings()) - set(conf.DEFAULTS))
    for group in ("RATE_LIMITS", "RETENTION_DAYS"):
        given = conf.user_settings().get(group) or {}
        unknown += [f"{group}['{key}']" for key in sorted(set(given) - set(conf.DEFAULTS[group]))]
    if unknown:
        found.append(Warning(f"Unknown BUGLOOP settings: {', '.join(unknown)}.", id="bugloop.W003"))
    for scope, rate in conf.get("RATE_LIMITS").items():
        try:
            ratelimit.parse(rate)
        except (AttributeError, KeyError, ValueError):
            found.append(
                Error(
                    f"BUGLOOP['RATE_LIMITS']['{scope}'] is not a rate.",
                    hint="Use a number and a period, such as '5/hour', or None for no limit.",
                    id="bugloop.E004",
                )
            )
    for name in ("AUTHENTICATE", "DISPATCH", "CLIENT_IP", "SCRUBBER"):
        try:
            conf.get_callable(name)
        except ImportError as error:
            found.append(Error(f"BUGLOOP['{name}'] cannot be imported: {error}", id="bugloop.E005"))
    return found


@register(Tags.urls)
def check_urls(app_configs=None, **kwargs):
    if not getattr(settings, "ROOT_URLCONF", None):
        return []
    try:
        reverse("bugloop:create")
    except NoReverseMatch:
        return [
            Error(
                "Bugloop's URLs are not installed.",
                hint="Add path('bugs/', include('bugloop.urls')) to your URL configuration.",
                id="bugloop.E002",
            )
        ]
    try:
        reverse("admin:bugloop_report_changelist")
    except NoReverseMatch:
        return [
            Warning(
                "Bug reports are not in this project's admin, so nobody can read them.",
                hint="Install Django's admin. If you use your own AdminSite, register "
                "Bugloop's models with it: see 'Your own admin site' in Bugloop's settings docs.",
                id="bugloop.W005",
            )
        ]
    return []


@register(Tags.security)
def check_storage(app_configs=None, **kwargs):
    if not conf.get("SCREENSHOTS") or not settings.MEDIA_ROOT:
        return []
    try:
        location = (
            private_storage.location
            if isinstance(private_storage, FileSystemStorage)
            else None
            if conf.get("STORAGE")
            else default_location()
        )
    except Exception as error:
        return [Error(f"BUGLOOP['STORAGE'] cannot be used: {error}", id="bugloop.E006")]
    if location is not None and _inside(location, settings.MEDIA_ROOT):
        return [
            Error(
                "Screenshots would be stored inside MEDIA_ROOT, which is usually public.",
                hint="Point BUGLOOP['STORAGE'] at a private location.",
                id="bugloop.E007",
            )
        ]
    return []


@register(Tags.caches, deploy=True)
def check_cache(app_configs=None, **kwargs):
    backend = settings.CACHES.get("default", {}).get("BACKEND", "")
    if backend.endswith(("LocMemCache", "DummyCache")):
        return [
            Warning(
                "The default cache is not shared between processes, so Bugloop's rate limits "
                "apply to each process separately, or not at all.",
                hint="Use Redis, Memcached or the database cache in production.",
                id="bugloop.W004",
            )
        ]
    return []

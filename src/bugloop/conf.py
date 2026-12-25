"""Settings for Bugloop.

All options live in a single ``BUGLOOP`` dict in your Django settings. Values are
read on every access so ``override_settings`` works in tests.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.utils.module_loading import import_string

DEFAULTS: dict[str, Any] = {
    # Public address of the Django site, used for links in emails.
    "BASE_URL": "",
    # Who hears about new reports.
    "NOTIFY_EMAILS": [],
    "ALLOW_GUESTS": True,
    # Store errors as they happen. Without this nothing can be linked.
    "CAPTURE_ERRORS": True,
    "SCREENSHOTS": True,
    "REFERENCE_PREFIX": "BUG",
    # Your app's version or commit, stored with reports and errors.
    "RELEASE": "",
    # Callable or dotted path: request -> user or None. None uses the session.
    "AUTHENTICATE": None,
    # Callable or dotted path: list of EmailDelivery ids -> None. None sends now.
    "DISPATCH": None,
    # A STORAGES alias, a Storage instance, or None for a private local folder.
    "STORAGE": None,
    # How many proxies you run in front of Django; see client_ip().
    "TRUSTED_PROXY_COUNT": 0,
    # Callable or dotted path: request -> address. Replaces the built-in lookup.
    "CLIENT_IP": None,
    # Callable or dotted path: text -> text. Runs after the built-in cleaning.
    "SCRUBBER": None,
    "MAX_FILES": 3,
    "MAX_FILE_MB": 5,
    "RATE_LIMITS": {
        "guest": "5/hour",
        "user": "20/hour",
        # Used for all guests together when their address cannot be told apart.
        "guest_shared": "60/hour",
        # Replies and answers per tracking link.
        "tracking": "20/hour",
        # "We received your report" emails per address.
        "received_email": "5/day",
    },
    "RETENTION_DAYS": {
        "unlinked_errors": 14,
        "attachments": 90,
        "reports": 180,
        # Resolved reports close by themselves after this long.
        "auto_close": 14,
        # How long a reporter can reopen a closed report.
        "reopen": 30,
    },
}


def user_settings() -> dict[str, Any]:
    return getattr(settings, "BUGLOOP", None) or {}


def get(name: str) -> Any:
    default = DEFAULTS[name]
    value = user_settings().get(name, default)
    if isinstance(default, dict):
        return {**default, **(value or {})}
    return value


def get_callable(name: str):
    """Return the function set for ``name``, importing a dotted path, or None."""
    value = get(name)
    return import_string(value) if isinstance(value, str) else value


def base_url() -> str:
    return (get("BASE_URL") or "").rstrip("/")

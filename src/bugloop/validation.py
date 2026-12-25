"""Turn an untrusted submission into clean values."""

from __future__ import annotations

import json
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext as _

from . import conf
from .scrub import clean_url, newlines, scrub_text

MAX_TEXT = 5000
MAX_CONTEXT = 64 * 1024
MAX_ERROR_IDS = 10
MAX_ENTRIES = 20

_BROWSER_KEYS = ("user_agent", "language", "timezone", "viewport", "screen", "pixel_ratio")


class Invalid(Exception):
    def __init__(self, fields: dict[str, str]):
        self.fields = fields
        super().__init__(fields)


class TooLarge(Exception):
    pass


def clean_context(raw: str) -> dict:
    """Keep only known keys. A malformed context is dropped, never an error:
    the person's own words matter more than the technical extras."""
    if len(raw) > MAX_CONTEXT:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}

    def entries(name):
        items = data.get(name)
        return (
            [i for i in items if isinstance(i, dict)][-MAX_ENTRIES:]
            if isinstance(items, list)
            else []
        )

    def number(value):
        ok = isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**53
        return value if ok else None

    result = {}
    browser = data.get("browser")
    if isinstance(browser, dict):
        browser = {k: scrub_text(browser[k], 300) for k in _BROWSER_KEYS if browser.get(k)}
        if browser:
            result["browser"] = browser
    if console := entries("console"):
        result["console"] = [
            {
                "level": scrub_text(i.get("level"), 20),
                "text": scrub_text(i.get("text"), 500),
                "at": number(i.get("at")),
            }
            for i in console
        ]
    if requests := entries("requests"):
        result["requests"] = [
            {
                "method": scrub_text(i.get("method"), 10),
                "url": scrub_text(clean_url(i.get("url")), 500),
                "status": number(i.get("status")) or 0,
                "at": number(i.get("at")),
            }
            for i in requests
        ]
    return result


def clean_error_ids(values: list[str]) -> list[uuid.UUID]:
    ids = []
    for value in ",".join(values)[:2000].split(","):
        try:
            ids.append(uuid.UUID(value.strip()))
        except ValueError:
            continue
    return ids[-MAX_ERROR_IDS:]


def image_type(upload) -> str | None:
    """The type according to the file's first bytes; its name proves nothing."""
    head = upload.read(12)
    upload.seek(0)
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def clean_files(uploads) -> list[tuple]:
    if uploads and not conf.get("SCREENSHOTS"):
        raise Invalid({"files": _("Images are not accepted here.")})
    if len(uploads) > conf.get("MAX_FILES"):
        raise Invalid({"files": _("Too many images.")})
    files = []
    for upload in uploads:
        if upload.size > conf.get("MAX_FILE_MB") * 1024 * 1024:
            raise TooLarge
        content_type = image_type(upload)
        if content_type is None:
            raise Invalid({"files": _("Only PNG, JPEG and WebP images are accepted.")})
        files.append((upload, content_type))
    return files


def clean_report(post, uploads, user) -> dict:
    """Return the arguments for ``services.create_report``."""
    errors, values = {}, {}
    for name in ("description", "expected", "steps"):
        text = newlines(post.get(name, "")).strip()
        if len(text) > MAX_TEXT:
            errors[name] = _("Please use at most %(limit)s characters.") % {"limit": MAX_TEXT}
        values[name] = scrub_text(text, MAX_TEXT)
    if not values["description"].strip():
        errors["description"] = _("Please describe what went wrong.")

    if user is not None:
        # The account's own address, so nobody can redirect someone's updates.
        email = getattr(user, user.get_email_field_name(), "") or ""
    else:
        email = post.get("email", "").strip()
    if email:
        try:
            validate_email(email)
            if len(email) > 254:
                raise ValidationError("too long")
        except ValidationError:
            if user is None:
                errors["email"] = _("Please enter a valid email address.")
            email = ""
    values["email"] = email

    if errors:
        raise Invalid(errors)
    values["page_url"] = scrub_text(clean_url(post.get("page_url")), 500)
    values["context"] = clean_context(post.get("context", ""))
    return {
        "values": values,
        "error_ids": clean_error_ids(post.getlist("error_ids")),
        "files": clean_files(uploads),
        "user": user,
    }

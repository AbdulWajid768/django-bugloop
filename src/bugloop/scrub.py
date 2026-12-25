"""Remove secrets before anything is stored.

Pattern matching cannot recognise every secret. It is a safety net on top of not
collecting local variables, request bodies, cookies or headers in the first place.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

from . import conf

REMOVED = "[removed]"
OPAQUE = "[id]"

# Starts at the beginning of a word and looks for the secret part only once:
# anything looser takes minutes on text such as "tokentokentoken...".
_SECRET_NAME = (
    r"(?<![\w-])(?=[\w-]*(?:passw(?:or)?d|passwd|secret|token|api[_-]?key|private[_-]?key"
    r"|access[_-]?key|credential|csrf|session[_-]?id|signature))[\w-]+"
)
_UUID = r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"

_JWT = (re.compile(r"\beyJ[\w-]+\.[\w-]+(?:\.[\w-]*)?"), REMOVED)
_BEARER = (re.compile(r"(?i)\b(bearer)\s+[\w.~+/=-]{6,}"), rf"\1 {REMOVED}")
# Credentials in URLs: scheme://user:password@host
_USERINFO = (re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/@]+@", re.I), rf"\1{REMOVED}@")

_PATTERNS = [
    _JWT,
    # Whole header lines
    (
        re.compile(r"(?im)((?:proxy-)?authorization|(?:set-)?cookie)(\\?[\"']?\s*[:=]\s*)[^\r\n]+"),
        rf"\1\2{REMOVED}",
    ),
    _BEARER,
    (re.compile(r"(?i)\b(basic|token)\s+(?=\S*\d)[\w.~+/=-]{16,}"), rf"\1 {REMOVED}"),
    _USERINFO,
    # name=value and "name": "value"
    (
        re.compile(
            rf"(?i)({_SECRET_NAME}\\?[\"']?\s*(?:[:=]|=>)\s*)"
            r"(\\?\"[^\"\r\n]*\"?|\\?'[^'\r\n]*'?|[^\s,;&<>}\])]+)"
        ),
        rf"\1{REMOVED}",
    ),
    # "password is hunter2"
    (re.compile(r"(?i)\b(pass(?:word|code|phrase)\s+(?:is|was)\s+)\S+"), rf"\1{REMOVED}"),
]
_ABSOLUTE_URL = re.compile(r"\bhttps?://[^\s\"'<>\\]+", re.I)
_PATH_QUERY = re.compile(r"/[^\s?#\"'<>]*\?[\w.\[\]%-]+=[^\s\"'<>]*")
_PATH_UUID = re.compile(rf"(?<=/){_UUID}(?![\w-])")
# Control characters, and halves of a split emoji, which databases refuse.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")

_SOURCE_PATTERNS = [
    # PASSWORD = "literal"
    (
        re.compile(
            rf"(?i)({_SECRET_NAME}[\"']?\]?\s*(?:[:=]|=>)\s*)[rbuf]{{0,2}}(?:\"[^\"]*\"|'[^']*')"
        ),
        rf'\1"{REMOVED}"',
    ),
    # "...password=abc123..." within a longer literal; names and calls have no digits
    (
        re.compile(rf"(?i)({_SECRET_NAME}=)(?=[^\s\"'(),{{]*\d)[^\s\"'(),{{&]+"),
        rf"\1{REMOVED}",
    ),
    (re.compile(r"(/[^\s?#\"'<>]*\?)[\w.-]+=[^\s\"'{<>]+"), rf"\1{REMOVED}"),
    _JWT,
    _BEARER,
    _USERINFO,
]


def _opaque(segment: str) -> bool:
    """Whether a path segment looks like an identifier or a token, not a word."""
    if re.fullmatch(_UUID, segment):
        return True
    if len(segment) < 20:
        return False
    return (
        len(segment) >= 64
        or any(c.isdigit() for c in segment)
        or (segment != segment.lower() and segment != segment.upper())
    )


def clean_url(url: str, limit: int = 500) -> str:
    """Keep the shape of a URL: no credentials, query values, fragment or tokens."""
    url = _CONTROL.sub("", str(url or "")).strip()
    try:
        parts = urlsplit(url)
        host = parts.netloc.rsplit("@", 1)[-1]
    except ValueError:
        return ""
    if parts.scheme and parts.scheme.lower() not in ("http", "https"):
        return ""
    path = "/".join(OPAQUE if _opaque(s) else s for s in parts.path.split("/"))
    names = [p.partition("=")[0] for p in parts.query.split("&") if "=" in p]
    names = [n for n in names if re.fullmatch(r"[\w.\[\]-]{1,40}", n) and not _opaque(n)]
    query = "&".join(f"{n}=" for n in names[:20])
    return urlunsplit((parts.scheme, host, path, query, ""))[:limit]


def _clean_match(match: re.Match) -> str:
    url = match.group(0)
    # Punctuation that ends a sentence is not part of the address.
    tail = re.search(r"[.,;:!?)\]]*$", url).group(0)
    return clean_url(url[: len(url) - len(tail)]) + tail


def newlines(text: str) -> str:
    """Browsers submit text boxes with Windows line endings."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def scrub_text(text, limit: int = 5000) -> str:
    """Clean free text: descriptions, console output, exception messages."""
    # Cut first so that a huge input cannot make the patterns slow, but leave
    # room so that a secret crossing the limit is still recognised.
    text = _CONTROL.sub("", newlines(str(text or "")))[: limit + 2000]
    text = _ABSOLUTE_URL.sub(_clean_match, text)
    text = _PATH_QUERY.sub(_clean_match, text)
    text = _PATH_UUID.sub(OPAQUE, text)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    custom = conf.get_callable("SCRUBBER")
    if custom:
        text = str(custom(text))
    return text[:limit]


def scrub_source(line: str, limit: int = 300) -> str:
    """Clean a line of source code, keeping it readable.

    Only literals are secrets here: ``token = get_token(request)`` stays as it is.
    """
    line = _CONTROL.sub("", line)[: limit + 200]
    for pattern, replacement in _SOURCE_PATTERNS:
        line = pattern.sub(replacement, line)
    return line[:limit]

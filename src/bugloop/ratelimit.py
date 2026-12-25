"""Fixed-window counters in Django's cache."""

from __future__ import annotations

import ipaddress
import logging
import threading
import time

from django.core.cache import cache
from django.utils.crypto import salted_hmac

from . import conf

logger = logging.getLogger("bugloop")

PERIODS = {"minute": 60, "hour": 3600, "day": 86400}


class _LocalCounter:
    """Per-process counts, used only while the cache cannot be reached."""

    def __init__(self):
        self._lock = threading.Lock()
        self._counts: dict[str, tuple[int, float]] = {}

    def hit(self, key: str, seconds: int) -> int:
        now = time.time()
        with self._lock:
            if len(self._counts) > 1000:
                self._counts = {k: v for k, v in self._counts.items() if v[1] > now}
                if len(self._counts) > 1000:
                    self._counts.clear()
            count = self._counts.get(key, (0, 0))[0] + 1
            self._counts[key] = (count, now + seconds)
            return count


_local = _LocalCounter()


def count(scope: str, ident: str, seconds: int) -> int:
    """Count one more use of ``scope`` by ``ident`` and return the total."""
    window = int(time.time() // seconds)
    # Addresses and emails are hashed: cache keys are not a place for them.
    digest = salted_hmac("bugloop.ratelimit", ident, algorithm="sha256").hexdigest()[:32]
    key = f"bugloop:{scope}:{window}:{digest}"
    try:
        cache.add(key, 0, seconds + 5)
        return cache.incr(key)
    except Exception:
        logger.warning("Bugloop could not use the cache for limits", exc_info=True)
        return _local.hit(key, seconds)


def parse(rate: str | None) -> tuple[int, int] | None:
    """``"5/hour"`` -> ``(5, 3600)``; None turns a limit off."""
    if not rate:
        return None
    number, _, period = rate.partition("/")
    return int(number), PERIODS[period.strip()]


def allow(scope: str, ident: str) -> tuple[bool, int]:
    """Return whether this use is within ``RATE_LIMITS`` and the seconds to wait."""
    rate = parse(conf.get("RATE_LIMITS").get(scope))
    if rate is None:
        return True, 0
    limit, seconds = rate
    if count(scope, ident, seconds) <= limit:
        return True, 0
    return False, seconds - int(time.time() % seconds)


def client_ip(request) -> str:
    """The caller's address, or "" when it cannot be trusted to be theirs."""
    custom = conf.get_callable("CLIENT_IP")
    if custom:
        return custom(request) or ""
    proxies = conf.get("TRUSTED_PROXY_COUNT")
    if proxies:
        # Each proxy appends the address it saw. Counting from the right skips
        # anything the caller put in the header.
        chain = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")]
        address = chain[-proxies] if len(chain) >= proxies else ""
    else:
        address = request.META.get("REMOTE_ADDR", "")
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return ""
    # A server listening on IPv6 sees 192.0.2.1 as ::ffff:192.0.2.1.
    parsed = getattr(parsed, "ipv4_mapped", None) or parsed
    if not proxies and (parsed.is_private or parsed.is_loopback):
        return ""  # probably a proxy nobody configured
    if parsed.version == 6:
        # One household or server usually holds a whole /64.
        return str(ipaddress.ip_network((parsed, 64), strict=False).network_address)
    return str(parsed)


def allow_guest(request) -> tuple[bool, int]:
    address = client_ip(request)
    if address:
        return allow("guest", address)
    logger.warning(
        "Bugloop cannot tell guests apart by address, so they share one limit. "
        "Set BUGLOOP['TRUSTED_PROXY_COUNT'] if Django runs behind a proxy."
    )
    return allow("guest_shared", "all")

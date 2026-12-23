"""Web-side gates for POST /api/assistant/ask, checked BEFORE anything is queued (no model, no worker slot):

* visitor identity and a per-visitor limit. The public page calls the backend through the Next.js proxy with one
  server-side key, and nginx sets X-Real-IP to the proxy's address, so every visitor used to share one IP bucket. The
  proxy now sends the visitor's IP in X-Visitor-Ip with an HMAC-SHA256 signature (X-Visitor-Sig) made with the shared
  secret STEWARDS_VISITOR_SECRET; an unsigned or forged header is ignored (falls back to X-Real-IP / REMOTE_ADDR).
* a global daily question budget: past it, answers switch to degraded mode (passages, no model call), so no number
  of visitors can drain the Claude subscription.
* an in-flight cap: with two worker slots, a seventh queued question gets "busy" now instead of a 300 s timeout.
* the Claude health record (written by the worker and the probe task): a broken login also means degraded mode.

Counters live in the default cache (Redis in production, locmem in tests). Raw IPs are never stored.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from datetime import date

from django.core.cache import cache

logger = logging.getLogger(__name__)

HEALTH_KEY = "assistant:health"
INFLIGHT_KEY = "assistant:inflight"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def visitor_limits() -> tuple[int, int]:
    return _env_int("STEWARDS_VISITOR_PER_MINUTE", 3), _env_int("STEWARDS_VISITOR_PER_DAY", 30)


def daily_limit() -> int:
    return _env_int("STEWARDS_DAILY_QUESTIONS", 300)


def max_inflight() -> int:
    return _env_int("STEWARDS_MAX_INFLIGHT", 6)


def sign_ip(ip: str, secret: str) -> str:
    return hmac.new(secret.encode(), ip.encode(), hashlib.sha256).hexdigest()


def visitor_id(request) -> tuple[str, str]:
    """(hashed visitor id, where it came from: signed | x-real-ip | remote_addr)."""
    secret = os.environ.get("STEWARDS_VISITOR_SECRET", "")
    ip = (request.headers.get("X-Visitor-Ip") or "").strip()
    sig = (request.headers.get("X-Visitor-Sig") or "").strip().lower()
    if secret and ip and sig and hmac.compare_digest(sign_ip(ip, secret), sig):
        source = "signed"
    elif request.META.get("HTTP_X_REAL_IP"):
        ip, source = request.META["HTTP_X_REAL_IP"].strip(), "x-real-ip"
    else:
        ip, source = request.META.get("REMOTE_ADDR", "unknown"), "remote_addr"
    logger.info("assistant.visitor source=%s signed_header=%s", source, bool(request.headers.get("X-Visitor-Ip")))
    return hashlib.sha256(ip.encode()).hexdigest()[:16], source


def _bump(key: str, ttl: int) -> int:
    cache.add(key, 0, ttl)
    try:
        return cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.set(key, 1, ttl)
        return 1


def limit_unsigned() -> bool:
    """Whether to apply per-visitor limits to an identity that is NOT a signed visitor header. Off by default: behind the
    Next.js proxy, X-Real-IP is the proxy's address, so every visitor shares one bucket and a few testers can lock the
    page for everyone for the rest of the day (seen on Dec 23). The global daily budget still applies."""
    return os.environ.get("STEWARDS_LIMIT_UNSIGNED", "0") == "1"


def count_identity(source: str) -> None:
    _bump(f"assistant:ident:{source}:{date.today().isoformat()}", 2 * 86400)


def identity_counts() -> dict:
    today = date.today().isoformat()
    return {s: int(cache.get(f"assistant:ident:{s}:{today}") or 0) for s in ("signed", "x-real-ip", "remote_addr")}


def visitor_allowed(vid: str, source: str = "signed") -> tuple[bool, str]:
    """(allowed, which limit was hit: "" | "minute" | "day")."""
    if source != "signed" and not limit_unsigned():
        return True, ""
    per_min, per_day = visitor_limits()
    minute = int(time.time() // 60)
    if _bump(f"assistant:v:{vid}:m:{minute}", 120) > per_min:
        return False, "minute"
    if _bump(f"assistant:v:{vid}:d:{date.today().isoformat()}", 2 * 86400) > per_day:
        return False, "day"
    return True, ""


def budget_take() -> bool:
    """Count one question against today's budget. False = over budget (answer in degraded mode)."""
    return _bump(f"assistant:budget:{date.today().isoformat()}", 2 * 86400) <= daily_limit()


def budget_used() -> int:
    return int(cache.get(f"assistant:budget:{date.today().isoformat()}") or 0)


def inflight_enter() -> bool:
    if _bump(INFLIGHT_KEY, 600) > max_inflight():
        inflight_exit()
        return False
    return True


def inflight_exit() -> None:
    try:
        if int(cache.get(INFLIGHT_KEY) or 0) > 0:
            cache.decr(INFLIGHT_KEY)
    except ValueError:
        pass


def inflight() -> int:
    return int(cache.get(INFLIGHT_KEY) or 0)


def record_health(ok: bool, code: str = "ok") -> None:
    cache.set(HEALTH_KEY, {"ok": ok, "code": code, "at": int(time.time())}, 2 * 3600)


def health() -> dict:
    return cache.get(HEALTH_KEY) or {"ok": None, "code": "unknown", "at": None}


def claude_down() -> bool:
    """True when the last record says the login is broken (the worker records every answer's outcome)."""
    return health().get("code") == "auth_expired"

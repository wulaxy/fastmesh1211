"""Authentication and audit-log redaction."""
from __future__ import annotations

import re
import secrets
import threading
import time

from fastapi import Header, HTTPException, Request

from .core import settings

_SENSITIVE_RE = re.compile(
    r"(token|password|passwd|secret|api[_-]?key|authorization|credential)",
    re.I)
_LONG_SECRET_RE = re.compile(r"^[A-Za-z0-9_\-+/=]{32,}$")


def redact_args(args: list | None) -> list[str]:
    out: list[str] = []
    mask_next = False
    for a in args or []:
        a = str(a)
        if mask_next:
            out.append("<redacted>")
            mask_next = False
            continue
        if _SENSITIVE_RE.search(a):
            if "=" in a:
                out.append(a.split("=", 1)[0] + "=<redacted>")
            else:
                out.append(a)
                mask_next = True
            continue
        if _LONG_SECRET_RE.match(a):
            out.append("<redacted>")
            continue
        out.append(a if len(a) <= 200 else a[:200] + "...<truncated>")
    return out


def redact_query(qs: str) -> str:
    if not qs:
        return ""
    parts = []
    for kv in qs.split("&"):
        k = kv.split("=", 1)[0]
        parts.append(k + "=<redacted>" if _SENSITIVE_RE.search(k)
                     else kv[:300])
    return "?" + "&".join(parts)


# Failed-auth rate limit: the token is full machine control, so slow
# down guessing even inside the private network. Per source IP,
# sliding window; a success clears the counter.
AUTH_FAIL_LIMIT = 10
AUTH_FAIL_WINDOW = 60.0
_auth_failures: dict[str, list[float]] = {}
_auth_lock = threading.Lock()


def _auth_rate_limited(ip: str, now: float) -> bool:
    with _auth_lock:
        hits = [t for t in _auth_failures.get(ip, [])
                if now - t < AUTH_FAIL_WINDOW]
        _auth_failures[ip] = hits
        return len(hits) >= AUTH_FAIL_LIMIT


def _record_auth_failure(ip: str, now: float) -> None:
    with _auth_lock:
        _auth_failures.setdefault(ip, []).append(now)


def _clear_auth_failures(ip: str) -> None:
    with _auth_lock:
        _auth_failures.pop(ip, None)


async def require_token(
    request: Request,
    x_fastmesh_token: str | None = Header(default=None,
                                          alias="X-FastMesh-Token"),
    x_legacy_token: str | None = Header(default=None,
                                        alias="X-Muse-Token"),
) -> None:
    # X-Muse-Token is the pre-rename header, kept for compatibility.
    ip = request.client.host if request.client else ""
    now = time.monotonic()
    if _auth_rate_limited(ip, now):
        raise HTTPException(
            status_code=429,
            detail="too many failed authentication attempts; "
                   "wait a minute and retry")
    supplied = x_fastmesh_token or x_legacy_token
    if (not settings.token or not supplied
            or not secrets.compare_digest(supplied, settings.token)):
        _record_auth_failure(ip, now)
        raise HTTPException(status_code=401, detail="unauthorized")
    _clear_auth_failures(ip)

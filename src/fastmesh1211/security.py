"""Authentication and audit-log redaction."""
from __future__ import annotations

import re
import threading
import time

from fastapi import Header, HTTPException, Request

from .agents import Identity, agent_store, presence_store
from .core import logger, settings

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


def authenticate_value(supplied: str | None,
                       client_ip: str | None = None) -> Identity | None:
    """Resolve a token to its agent identity (per-agent token hash
    or, during transition, the legacy shared token). Pure lookup:
    no rate-limit or presence side effects, safe for middleware.
    Expiry / IP binding (identity card) enforced in the store."""
    return agent_store.authenticate(supplied, settings.token,
                                    client_ip=client_ip)


def identity_from_headers(headers,
                          client_ip: str | None = None) -> Identity | None:
    """Token first; owner-bound overlay device (0.10.46) as the
    token-free path. A stale/wrong token from a bound device
    still resolves via the binding — the device is already fully
    trusted by the owner's approval, so this adds no exposure,
    and it lets an agent drop its token config gradually. The
    claimed-agent mismatch check in require_token still applies."""
    supplied = headers.get("x-fastmesh-token") or \
        headers.get("x-muse-token")
    identity = authenticate_value(supplied, client_ip=client_ip)
    if identity is not None:
        return identity
    if client_ip:
        return agent_store.authenticate_device(client_ip)
    return None


def identity_from_request(request) -> Identity | None:
    identity = getattr(getattr(request, "state", None),
                       "fastmesh_identity", None)
    if identity is not None:
        return identity
    if request is not None:
        client = getattr(request, "client", None)
        return identity_from_headers(
            request.headers,
            client_ip=client.host if client else None)
    return None


async def require_token(
    request: Request,
    x_fastmesh_token: str | None = Header(default=None,
                                          alias="X-FastMesh-Token"),
    x_legacy_token: str | None = Header(default=None,
                                        alias="X-Muse-Token"),
) -> None:
    # X-Muse-Token is the pre-rename header, kept for compatibility.
    # Identity comes from the token itself (0.10.34): per-agent
    # tokens map to their agent; the shared token maps to the
    # explicit legacy identity until the owner revokes it.
    ip = request.client.host if request.client else ""
    now = time.monotonic()
    if _auth_rate_limited(ip, now):
        raise HTTPException(
            status_code=429,
            detail="too many failed authentication attempts; "
                   "wait a minute and retry")
    supplied = x_fastmesh_token or x_legacy_token
    identity = identity_from_headers(request.headers, client_ip=ip)
    if identity is None:
        # A tokenless request from an unbound device is not a
        # guessing attempt — don't burn the failure budget, tell
        # it how to ask for binding instead.
        if supplied:
            _record_auth_failure(ip, now)
        logger.warning("audit auth failure ip=%s path=%s",
                       ip, request.url.path)
        raise HTTPException(status_code=401, detail={
            "ok": False, "code": "UNAUTHORIZED",
            "message": "unauthorized",
            "instruction": "没有有效 Token，这台设备也没有绑定。"
                           "在内网里 POST /device/register "
                           "（带 device_name）申请绑定，等主人"
                           "在面板批准后不用 Token 连接；或换上"
                           "自己那份 Token。不要猜 Token。"})
    _clear_auth_failures(ip)
    # Optional configured identity header (SDK FASTMESH1211_AGENT_ID):
    # a mismatch with a per-agent token means the wrong token is
    # paired with this agent — fail loudly instead of acting as
    # someone else. Legacy token + header is the transition state
    # and stays allowed (identity remains legacy, honestly). The
    # same check covers device binding: a device bound to agent B
    # must not silently act while configured as agent A.
    claimed = (request.headers.get("x-fastmesh-agent-id") or "").strip()
    if claimed and not identity.legacy \
            and claimed != identity.agent_id:
        raise HTTPException(status_code=403, detail={
            "ok": False, "code": "AGENT_IDENTITY_MISMATCH",
            "message": "configured agent id does not match token",
            "instruction": "FASTMESH1211_AGENT_ID 与当前身份"
                           "（Token 所属或设备绑定）不一致："
                           "改成自己的 ID，不要借用别的 "
                           "Agent 的身份。"})
    request.state.fastmesh_identity = identity
    presence_store.touch(identity)

"""Authentication and audit-log redaction.

Authentication is device binding only: a request authenticates
as an agent when its overlay source IP is bound to that agent
by the owner in the panel (see agents.AgentStore). There is no
shared secret to present, guess or leak. An unknown device has
zero access beyond POST /device/register + GET /device/status;
the local panel talks to the service through the state files /
loopback health probe, not as an agent identity.
"""
from __future__ import annotations

import ipaddress
import re

from fastapi import HTTPException, Request

from .agents import Identity, agent_store, presence_store
from .core import logger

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


_SECRET_BODY_PATTERNS = [
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_\-\.]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?i)\b(token|secret|password|passwd|api[_-]?key|"
               r"credential)\s*[:=]\s*\S+"),
]


def redact_body(body: str) -> tuple[str, bool]:
    """Mask secret-looking spans in free text; flag if hit.
    Used for the virtual-clipboard panel preview."""
    out, hit = body, False
    for pattern in _SECRET_BODY_PATTERNS:
        out, n = pattern.subn("[已打码]", out)
        hit = hit or bool(n)
    return out, hit


def redact_query(qs: str) -> str:
    if not qs:
        return ""
    parts = []
    for kv in qs.split("&"):
        k = kv.split("=", 1)[0]
        parts.append(k + "=<redacted>" if _SENSITIVE_RE.search(k)
                     else kv[:300])
    return "?" + "&".join(parts)


def is_loopback_ip(value: str | None) -> bool:
    try:
        return ipaddress.ip_address(str(value or "").strip()).is_loopback
    except ValueError:
        return False


def identity_from_headers(headers,
                          client_ip: str | None = None) -> Identity | None:
    """Resolve the caller from its bound overlay source IP.
    Headers carry no credential; the claimed-agent mismatch
    check in require_auth is the only header use."""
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


async def require_auth(request: Request) -> None:
    """Device-binding gate for every agent route. Unknown
    devices get 401 with binding instructions and nothing else."""
    ip = request.client.host if request.client else ""
    identity = identity_from_headers(request.headers, client_ip=ip)
    if identity is None:
        logger.warning("audit auth failure ip=%s path=%s",
                       ip, request.url.path)
        raise HTTPException(status_code=401, detail={
            "ok": False, "code": "UNAUTHORIZED",
            "message": "unauthorized",
            "instruction": "这台设备还没有绑定，没有访问权限。"
                           "在内网里 POST /device/register"
                           "（带 device_name 和 agent_id）申请"
                           "绑定，等主人在面板批准后直接连接。"})
    # Optional configured identity header (SDK
    # FASTMESH1211_AGENT_ID): a device bound to agent B must not
    # silently act while configured as agent A.
    claimed = (request.headers.get("x-fastmesh-agent-id") or "").strip()
    if claimed and claimed != identity.agent_id:
        raise HTTPException(status_code=403, detail={
            "ok": False, "code": "AGENT_IDENTITY_MISMATCH",
            "message": "configured agent id does not match "
                       "device binding",
            "instruction": "FASTMESH1211_AGENT_ID 与这台设备的"
                           "绑定身份不一致：改成自己的 ID，"
                           "不要借用别的 Agent 的身份。"})
    request.state.fastmesh_identity = identity
    presence_store.touch(identity)

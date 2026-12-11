"""Authentication and audit-log redaction."""
from __future__ import annotations

import re
import secrets

from fastapi import Header, HTTPException

from .core import settings

_SENSITIVE_RE = re.compile(r"(token|password|passwd|secret|api[_-]?key|authorization|credential)", re.I)
_LONG_SECRET_RE = re.compile(r"^[A-Za-z0-9_\-+/=]{32,}$")

def redact_args(args):
    out=[]; mask_next=False
    for a in args or []:
        a=str(a)
        if mask_next:
            out.append("<redacted>"); mask_next=False; continue
        if _SENSITIVE_RE.search(a):
            if "=" in a: out.append(a.split("=",1)[0]+"=<redacted>")
            else: out.append(a); mask_next=True
            continue
        if _LONG_SECRET_RE.match(a):
            out.append("<redacted>"); continue
        out.append(a if len(a)<=200 else a[:200]+"...<truncated>")
    return out

def redact_query(qs: str) -> str:
    if not qs: return ""
    parts=[]
    for kv in qs.split("&"):
        k=kv.split("=",1)[0]
        parts.append(k+"=<redacted>" if _SENSITIVE_RE.search(k) else kv[:300])
    return "?"+"&".join(parts)


async def require_token(
    x_fastmesh_token: str | None = Header(default=None, alias="X-FastMesh-Token"),
    x_legacy_token: str | None = Header(default=None, alias="X-Muse-Token"),
):
    # X-Muse-Token is the pre-rename header, kept for compatibility.
    supplied = x_fastmesh_token or x_legacy_token
    if not settings.token or not supplied or not secrets.compare_digest(supplied, settings.token):
        raise HTTPException(status_code=401, detail="unauthorized")

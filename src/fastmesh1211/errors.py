"""Unified error response shape.

Every error returns {"detail": ..., "code": ..., "message": ...}.
`detail` keeps its historical value (string, or dict for structured
errors like the 409 element-candidates payload) so existing clients
keep working; `code` is a stable machine-readable name and `message`
a human-readable string.
"""
from __future__ import annotations

from typing import Any

_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    423: "locked",
    429: "rate_limited",
    500: "internal_error",
    501: "not_implemented",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}


def error_body(status: int, detail: Any) -> dict:
    if isinstance(detail, dict):
        message = str(detail.get("message") or _CODES.get(status, "error"))
        body = dict(detail)
        body.setdefault("detail", detail)
    else:
        message = str(detail)
        body = {"detail": detail}
    # A structured detail may carry its own stable code (e.g.
    # USER_TAKEOVER on 423); never overwrite it with the generic name.
    body["code"] = body.get("code") or _CODES.get(status, "error")
    body["message"] = message
    return body

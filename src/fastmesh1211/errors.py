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


# Structured recovery (0.10.44): every error tells the agent
# whether retrying can help, whether to re-observe, and the next
# action. Recovery never bypasses authorization: capability/L3
# denials point at the owner, takeover points at waiting.
_RECOVERY = {
    "STALE_ELEMENT": (False, True,
                      "observe again and use a fresh element_ref; "
                      "never reuse old coordinates"),
    "STALE_EPOCH": (False, True,
                    "re-observe for the current epoch, then act"),
    "EPOCH_MISMATCH": (False, True,
                       "re-observe for the current epoch, then act"),
    "GUI_BUSY": (False, True,
                 "another agent holds the GUI lease; wait, then "
                 "re-observe — do not retry-loop"),
    "USER_TAKEOVER": (False, True,
                      "owner took over: stop GUI input, wait for "
                      "resume, then re-observe"),
    "CAPABILITY_DENIED": (False, False,
                          "capability not granted on your identity "
                          "card; ask the owner — do not bypass"),
    "NEEDS_RECONCILIATION": (False, True,
                             "check the original operation and "
                             "reconcile; never replay blindly"),
    "AMBIGUOUS_TARGET": (False, True,
                         "refine the target using the candidates, "
                         "or observe again"),
    "NOT_INVOKABLE": (False, True,
                      "observe again; use a parent/sibling "
                      "control or keyboard navigation"),
    "FOCUS_REFUSED": (False, True,
                      "observe again; click the element or "
                      "use Tab navigation"),
    "HWND_REUSED": (False, True,
                    "window handle recycled; re-observe windows"),
    "TASK_NOT_OWNED": (False, False,
                       "task belongs to another agent; read-only "
                       "for you — ask its owner"),
    "unauthorized": (False, False,
                     "device not bound or not allowlisted; "
                     "stop and tell the owner"),
    "forbidden": (False, False,
                  "not permitted; ask the owner — do not bypass"),
    "rate_limited": (True, False,
                     "wait before retrying; do not tight-loop"),
    "validation_error": (False, False,
                         "fix the request fields and resend"),
    "bad_request": (False, False,
                    "fix the request and resend"),
    "not_found": (False, True,
                  "target not found; re-observe before retrying"),
    "conflict": (False, True,
                 "state changed; re-observe, then decide"),
    "locked": (False, True,
               "locked/takeover; wait, then re-observe"),
    "internal_error": (False, True,
                       "server error; re-observe state before "
                       "any retry, check operation outcome"),
}


def _recovery_for(status: int, code: str, detail: Any):
    if isinstance(detail, dict):
        retryable = detail.get("retryable")
        reobserve = detail.get("reobserve_required")
        recovery = detail.get("recovery") or detail.get("instruction")
        if retryable is not None or recovery:
            return (bool(retryable), bool(reobserve),
                    recovery or "re-observe, then decide")
    if code in _RECOVERY:
        return _RECOVERY[code]
    if status >= 500:
        return _RECOVERY["internal_error"]
    return (False, status in (404, 409, 423),
            "re-observe, then decide")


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
    retryable, reobserve, recovery = _recovery_for(
        status, str(body["code"]), detail)
    body.setdefault("retryable", retryable)
    body.setdefault("reobserve_required", reobserve)
    body.setdefault("recovery", recovery)
    return body

"""Effect verification: condition-level settle + evidence (0.10.29).

An action receipt only proves input was sent. A postcondition
checked locally on the PC (no extra tunnel round trips) produces
an evidence receipt: confirmed / not_confirmed / violated /
unknown. No postcondition requested -> not_requested, never a
claimed confirmation. Settle is condition-level: poll the target
condition locally until it holds or the timeout expires; pixel
comparison is not used as proof of a semantic effect.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

KINDS = ("window_exists", "window_gone", "window_title",
         "element_exists", "element_value_contains", "text_present",
         "file_exists", "file_hash", "process_exists")


def _check(cond: dict) -> tuple[bool, object, str, bool]:
    """(met, observed, source, violated)."""
    kind = cond.get("kind")
    if kind in ("window_exists", "window_gone", "window_title",
                "element_exists"):
        from .waitcond import _check as wait_check
        met, detail = wait_check(cond)
        observed = detail.get("window") or detail.get("element") \
            or detail
        return met, _trim(observed), "window/uia", False
    if kind in ("element_value_contains", "text_present"):
        needle = str(cond.get("text") or cond.get("value_contains")
                     or "")
        if not needle:
            raise ValueError(f"{kind} needs text")
        from .uia import foreground_elements
        tree = foreground_elements(max_depth=8, max_elements=1000,
                                   include_value=True)
        if not tree.get("available"):
            return False, tree.get("error"), "uia", False
        for info in tree["elements"]:
            hay = f"{info.get('name') or ''} {info.get('value') or ''}"
            if needle in hay:
                return True, _trim(info), "uia", False
        return False, {"elements_seen": tree["count"]}, "uia", False
    if kind == "file_exists":
        path = Path(str(cond.get("path") or ""))
        return path.exists(), {"path": str(path),
                               "exists": path.exists()}, "file", False
    if kind == "file_hash":
        path = Path(str(cond.get("path") or ""))
        expected = str(cond.get("sha256") or "").lower()
        if not path.is_file():
            return False, {"path": str(path), "exists": False}, \
                "file", False
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return digest == expected, {"path": str(path),
                                    "sha256": digest}, "file", \
            bool(expected and digest != expected)
    if kind == "process_exists":
        from .core import psutil
        pid, name = cond.get("pid"), (cond.get("name") or "").lower()
        if psutil is None:
            return False, "psutil unavailable", "process", False
        if pid is not None:
            ok = psutil.pid_exists(int(pid))
            return ok, {"pid": pid, "exists": ok}, "process", False
        for proc in psutil.process_iter(["name"]):
            if name and name in (proc.info.get("name") or "").lower():
                return True, {"pid": proc.pid,
                              "name": proc.info.get("name")}, \
                    "process", False
        return False, {"name": name, "exists": False}, "process", False
    raise ValueError(f"unknown verify kind: {kind!r} (want {KINDS})")


def _trim(value):
    if isinstance(value, dict):
        return {k: v for k, v in value.items()
                if k in ("hwnd", "title", "process", "pid", "name",
                         "control_type", "automation_id", "value",
                         "visible", "minimized", "foreground")}
    return value


def verify(cond: dict | None, timeout: float = 5.0,
           before=None) -> dict:
    """Poll cond locally; return an evidence dict."""
    if not cond:
        return {"effect_status": "not_requested"}
    timeout = max(0.0, min(60.0, float(timeout)))
    t0 = time.monotonic()
    deadline = t0 + timeout
    last_observed, source, violated = None, "", False
    while True:
        try:
            met, last_observed, source, violated = _check(cond)
        except Exception as exc:
            return {"effect_status": "unknown",
                    "condition": cond, "observed": str(exc)[:200],
                    "source": source or "verify",
                    "waited_ms": int((time.monotonic() - t0) * 1000)}
        if met:
            ev = {"effect_status": "confirmed", "condition": cond,
                  "observed": last_observed, "source": source,
                  "waited_ms": int((time.monotonic() - t0) * 1000),
                  "freshness": "just_observed"}
            if before is not None:
                ev["before"] = before
                ev["after"] = last_observed
            return ev
        if time.monotonic() >= deadline:
            ev = {"effect_status": "violated" if violated
                  else "not_confirmed",
                  "condition": cond, "observed": last_observed,
                  "source": source,
                  "waited_ms": int((time.monotonic() - t0) * 1000),
                  "freshness": "just_observed"}
            if before is not None:
                ev["before"] = before
                ev["after"] = last_observed
            return ev
        time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))

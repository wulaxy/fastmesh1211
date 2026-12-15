"""Unified state envelope, observation-bound element refs, after-predicates.

0.10.44 efficiency batch: observe and act share one envelope
(snapshot_id/state_version/window/elements/status) so an agent
does more per round trip. Element refs are short-lived, bound to
one observation + window + epoch; stale refs fail explicitly
(STALE_ELEMENT) and are never auto-refreshed or replayed on old
coordinates. After-predicates are a whitelist (visible / focused /
text_contains, scoped) evaluated locally server-side.
"""
from __future__ import annotations

import threading
import time
import uuid

from fastapi import HTTPException

REF_TTL_SECONDS = 120.0
_MAX_REFS = 4000
_lock = threading.Lock()
_version = 0
_refs: dict[str, dict] = {}


def _next_version() -> int:
    global _version
    with _lock:
        _version += 1
        return _version


def new_snapshot_id() -> str:
    return uuid.uuid4().hex[:16]


def _prune(now: float) -> None:
    dead = [k for k, v in _refs.items() if v["expires"] <= now]
    for k in dead:
        del _refs[k]
    while len(_refs) > _MAX_REFS:
        _refs.pop(next(iter(_refs)))


def register_elements(snapshot_id: str, window: dict | None,
                      elements: list[dict], *, epoch=None,
                      agent_id: str | None = None) -> list[dict]:
    """Attach element_ref to each element dict (in place copies)."""
    now = time.time()
    out = []
    with _lock:
        _prune(now)
        for i, el in enumerate(elements):
            ref = f"el_{snapshot_id}_{i}"
            _refs[ref] = {
                "snapshot_id": snapshot_id,
                "window": dict(window or {}),
                "name": el.get("name", ""),
                "automation_id": el.get("automation_id", ""),
                "control_type": el.get("control_type", ""),
                "rect": el.get("rect"),
                "epoch": epoch,
                "agent_id": agent_id,
                "expires": now + REF_TTL_SECONDS,
            }
            out.append({**el, "element_ref": ref})
    return out


def lookup_ref(ref: str) -> dict | None:
    with _lock:
        _prune(time.time())
        rec = _refs.get(ref or "")
        return dict(rec) if rec else None


def stale_element(ref: str, reason: str) -> HTTPException:
    return HTTPException(status_code=409, detail={
        "ok": False, "code": "STALE_ELEMENT",
        "message": f"element_ref {ref!r} is stale: {reason}",
        "retryable": False, "reobserve_required": True,
        "recovery": "observe again and use a fresh element_ref; "
                    "never reuse old coordinates",
        "instruction": "元素引用已过期，重新观察拿新引用，不要用旧坐标。"})


def envelope(*, snapshot_id: str | None = None, window=None,
             elements=None, status: str = "observed",
             base_snapshot_id: str | None = None,
             truncated: bool = False, extra: dict | None = None,
             extra_diff: dict | None = None) -> dict:
    env = {
        "snapshot_id": snapshot_id or new_snapshot_id(),
        "state_version": _next_version(),
        "base_snapshot_id": base_snapshot_id,
        "window": window,
        "elements": elements if elements is not None else [],
        "elements_truncated": truncated,
        "status": status,
    }
    if extra_diff:
        env.update(extra_diff)
    if extra:
        env.update(extra)
    return env


# ---------------------------------------------------------- predicates

_PREDICATES = ("visible", "focused", "text_contains")


def validate_after(after) -> dict | None:
    if after is None:
        return None
    if not isinstance(after, dict) or after.get("kind") not in _PREDICATES:
        raise HTTPException(status_code=400, detail={
            "code": "bad_predicate",
            "message": f"after.kind must be one of {_PREDICATES}",
            "retryable": False, "reobserve_required": False,
            "recovery": "use a whitelist predicate: visible, "
                        "focused, or text_contains (scoped)"})
    if after["kind"] == "text_contains" and not str(
            after.get("text") or ""):
        raise HTTPException(status_code=400, detail={
            "code": "bad_predicate",
            "message": "text_contains needs non-empty text",
            "retryable": False, "reobserve_required": False,
            "recovery": "provide after.text and a scope "
                        "(element_ref, name, automation_id or window)"})
    return after


def _match_elements(after: dict, elements: list[dict]) -> list[dict]:
    ref = after.get("element_ref")
    if ref:
        return [e for e in elements if e.get("element_ref") == ref]
    name = after.get("name")
    aid = after.get("automation_id")
    ctype = after.get("control_type")
    out = []
    for e in elements:
        if name is not None and name.lower() not in (
                e.get("name") or "").lower():
            continue
        if aid is not None and e.get("automation_id") != aid:
            continue
        if ctype is not None and (e.get("control_type") or "").lower() \
                != ctype.lower().removesuffix("control"):
            continue
        out.append(e)
    return out


def check_predicate(after: dict) -> tuple[bool, dict]:
    """Evaluate once against the foreground window (scoped)."""
    from .uia import foreground_elements
    tree = foreground_elements(max_depth=8, max_elements=1000,
                               include_value=True)
    if not tree.get("available"):
        return False, {"error": tree.get("error")}
    elements = tree["elements"]
    kind = after["kind"]
    if kind == "text_contains":
        needle = str(after["text"]).lower()
        scoped = _match_elements(after, elements) \
            if any(after.get(k) for k in
                   ("element_ref", "name", "automation_id",
                    "control_type")) else elements
        for e in scoped:
            hay = f"{e.get('name') or ''}\n{e.get('value') or ''}"
            if needle in hay.lower():
                return True, {"element": e, "window": tree["window"]}
        title = (tree["window"] or {}).get("title") or ""
        if not any(after.get(k) for k in
                   ("element_ref", "name", "automation_id")) \
                and needle in title.lower():
            return True, {"window": tree["window"]}
        return False, {"window": tree["window"],
                       "elements_seen": len(scoped)}
    found = _match_elements(after, elements)
    if kind == "visible":
        vis = [e for e in found if not e.get("offscreen")
               and (e.get("rect") or {}).get("width")]
        return bool(vis), {"element": vis[0] if vis else None,
                           "window": tree["window"]}
    # focused
    foc = [e for e in found if e.get("has_keyboard_focus")]
    if not any(after.get(k) for k in
               ("element_ref", "name", "automation_id",
                "control_type")):
        foc = [e for e in elements if e.get("has_keyboard_focus")]
    return bool(foc), {"element": foc[0] if foc else None,
                       "window": tree["window"]}


def wait_predicate(after: dict | None, wait_ms: int = 0) -> dict:
    """Effect evidence for an after-predicate. wait_ms=0 checks
    once; >0 polls locally until timeout, returning last state."""
    if not after:
        return {"effect": "not_requested", "predicate": None}
    validate_after(after)
    wait_ms = max(0, min(30_000, int(wait_ms or 0)))
    t0 = time.monotonic()
    deadline = t0 + wait_ms / 1000.0
    while True:
        met, detail = check_predicate(after)
        if met or time.monotonic() >= deadline:
            return {
                "effect": "confirmed" if met else "not_confirmed",
                "predicate": after,
                "waited_ms": int((time.monotonic() - t0) * 1000),
                "timed_out": not met and wait_ms > 0,
                "observed": detail,
            }
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))


# ---------------------------------------------------------- element diff
# 0.10.45 batch2: observe(since=snapshot_id) returns only changed
# elements when the baseline is provably continuous (same agent,
# same window hwnd+pid, same walk params, neither side truncated).
# Anything else = full elements + reset=true. Identity key is
# occurrence-indexed (automation_id, control_type, name, depth):
# a rename is remove+add, never a silent miss. Applying upserts +
# removed_keys to the baseline element set reproduces the full set
# exactly (test-enforced against full snapshots).

_SNAP_TTL_SECONDS = 300.0
_MAX_SNAPS = 64
_snaps: dict[str, dict] = {}


def element_key(el: dict, occurrence: int = 0) -> str:
    return "|".join([
        str(el.get("automation_id") or ""),
        str(el.get("control_type") or ""),
        str(el.get("name") or ""),
        str(el.get("depth") or 0),
        str(occurrence)])


def keyed_elements(elements: list[dict]) -> list[dict]:
    """Attach element_key (occurrence-indexed identity) to copies."""
    seen: dict[str, int] = {}
    out = []
    for el in elements:
        base = element_key(el)
        occ = seen.get(base, 0)
        seen[base] = occ + 1
        out.append({**el, "element_key": element_key(el, occ)})
    return out


def _comparable(el: dict) -> dict:
    return {k: v for k, v in el.items()
            if k not in ("element_ref", "element_key")}


def remember_snapshot(snapshot_id: str, window, elements, *,
                      agent_id=None, truncated: bool = False,
                      depth: int = 6, max_elements: int = 300) -> None:
    now = time.time()
    with _lock:
        for k in [k for k, v in _snaps.items()
                  if v["expires"] <= now]:
            del _snaps[k]
        while len(_snaps) >= _MAX_SNAPS:
            _snaps.pop(next(iter(_snaps)))
        _snaps[snapshot_id] = {
            "window": dict(window or {}),
            "elements": keyed_elements(elements),
            "agent_id": agent_id, "truncated": bool(truncated),
            "depth": depth, "max_elements": max_elements,
            "expires": now + _SNAP_TTL_SECONDS}


def diff_elements(since: str | None, window, elements, *,
                  agent_id=None, truncated: bool = False,
                  depth: int = 6, max_elements: int = 300):
    """(mode, upserts, removed_keys). mode='delta' only when the
    baseline is continuous; else 'full' (caller marks reset)."""
    current = keyed_elements(elements)
    if not since:
        return "full", current, []
    with _lock:
        base = _snaps.get(since)
        base = dict(base) if base else None
    if base is None or base["expires"] <= time.time():
        return "full", current, []
    bw, cw = base["window"], dict(window or {})
    if (base["agent_id"] != agent_id or base["truncated"]
            or truncated or base["depth"] != depth
            or base["max_elements"] != max_elements
            or not bw.get("hwnd") or bw.get("hwnd") != cw.get("hwnd")
            or bw.get("pid") != cw.get("pid")):
        return "full", current, []
    old = {e["element_key"]: e for e in base["elements"]}
    new = {e["element_key"]: e for e in current}
    upserts = [e for k, e in new.items()
               if k not in old
               or _comparable(old[k]) != _comparable(e)]
    removed = [k for k in old if k not in new]
    return "delta", upserts, removed


def apply_delta(baseline_elements: list[dict],
                envelope: dict) -> list[dict]:
    """Client merge: baseline + delta envelope = full element set.
    Full/reset envelopes replace the baseline outright."""
    if envelope.get("diff_mode") != "delta":
        return list(envelope.get("elements") or [])
    merged = {e["element_key"]: e
              for e in keyed_elements(baseline_elements)
              if "element_key" in e}
    for k in envelope.get("removed_keys") or []:
        merged.pop(k, None)
    for e in envelope.get("elements") or []:
        merged[e["element_key"]] = e
    return list(merged.values())

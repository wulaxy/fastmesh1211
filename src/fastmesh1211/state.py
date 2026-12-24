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


SLIM_TEXT_LIMIT = 80


def slim_element(el: dict) -> dict:
    """Lean wire copy of one observed element (P1).

    Drops null/empty automation_id/value/rect and default values
    (enabled=true, offscreen=false, has_keyboard_focus=false,
    depth=0); clients read a missing field as that default. Long
    name/value come back as the first 80 chars plus ``*_len``.
    Registration identity stays full-text in ``_refs``, so act by
    ref still matches long names.
    """
    out: dict = {}
    for key, value in el.items():
        if key in ("automation_id", "value", "rect") and (
                value is None or value == ""):
            continue
        if key == "enabled" and value is True:
            continue
        if key == "offscreen" and value is False:
            continue
        if key == "has_keyboard_focus" and value is False:
            continue
        if key == "depth" and value == 0:
            continue
        if key in ("name", "value") and isinstance(value, str) \
                and len(value) > SLIM_TEXT_LIMIT:
            out[key] = value[:SLIM_TEXT_LIMIT]
            out[f"{key}_len"] = len(value)
            continue
        out[key] = value
    return out


def slim_elements(elements: list[dict]) -> list[dict]:
    return [slim_element(el) for el in elements]


def slim_window(window: dict | None) -> dict | None:
    """Envelope window copy: the shared identity fields only;
    top-level foreground_window keeps the full record."""
    if not window:
        return window
    return {k: window[k] for k in ("hwnd", "title", "process", "pid")
            if k in window}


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


def _key_name(el: dict) -> str:
    raw = str(el.get("name") or "")
    length = el.get("name_len") or len(raw)
    if length > SLIM_TEXT_LIMIT:
        return raw[:SLIM_TEXT_LIMIT] + f"~{length}"
    return raw


def element_key(el: dict, occurrence: int = 0) -> str:
    return "|".join([
        str(el.get("automation_id") or ""),
        str(el.get("control_type") or ""),
        _key_name(el),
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
    # Adaptive: a delta covering most of the tree costs about
    # the same as full but also carries removed_keys and a
    # baseline dependency. Resync full instead (reset=true).
    if len(current) >= 20 and \
            len(upserts) + len(removed) >= 0.8 * len(current):
        return "full", current, []
    return "delta", upserts, removed


# ------------------------------------------------- observe token stats
# Server-side ledger (D): what observations actually cost, by
# mode. Bytes are measured on the slim element payload; the
# host-side model usage remains the final acceptance number.
_observe_stats: dict[str, dict] = {}


def record_observe(agent_id, mode: str, returned: int,
                   total: int, payload_bytes: int,
                   screenshot: bool = False,
                   reset: bool = False) -> None:
    key = agent_id or "unknown"
    with _lock:
        row = _observe_stats.setdefault(key, {
            "agent_id": key, "observes": 0, "full": 0,
            "delta": 0, "filtered": 0, "resets": 0,
            "elements_returned": 0, "elements_total": 0,
            "element_payload_bytes": 0, "screenshots": 0})
        row["observes"] += 1
        if mode in ("full", "delta", "filtered"):
            row[mode] += 1
        row["elements_returned"] += returned
        row["elements_total"] += total
        row["element_payload_bytes"] += payload_bytes
        row["screenshots"] += 1 if screenshot else 0
        row["resets"] += 1 if reset else 0


def observe_stats() -> dict:
    with _lock:
        rows = [dict(r) for r in _observe_stats.values()]
    totals = {k: sum(r[k] for r in rows) for k in (
        "observes", "full", "delta", "filtered", "resets",
        "elements_returned", "elements_total",
        "element_payload_bytes", "screenshots")}
    totals["delta_hit_rate"] = (
        round(totals["delta"] / totals["observes"], 3)
        if totals["observes"] else None)
    return {"totals": totals, "per_agent": rows}


# ------------------------------------------------- host usage ledger
# Host-reported model usage (final acceptance metric) + server-side
# event-wait vs poll counters. Usage is self-reported by the host,
# never used for authorization or scoring.
_usage: dict[str, dict] = {}
_usage_tasks: dict[str, dict] = {}
_usage_events: dict[str, int] = {"wait_events": 0, "poll_events": 0}


def record_usage(agent_id, *, input_tokens: int = 0,
                 cached_tokens: int = 0, output_tokens: int = 0,
                 task_id: str | None = None,
                 model: str | None = None) -> None:
    key = agent_id or "unknown"
    with _lock:
        row = _usage.setdefault(key, {
            "agent_id": key, "reports": 0, "input_tokens": 0,
            "cached_tokens": 0, "output_tokens": 0})
        row["reports"] += 1
        row["input_tokens"] += input_tokens
        row["cached_tokens"] += cached_tokens
        row["output_tokens"] += output_tokens
        if task_id:
            t = _usage_tasks.setdefault(task_id[:128], {
                "task_id": task_id[:128], "agent_id": key,
                "input_tokens": 0, "cached_tokens": 0,
                "output_tokens": 0, "model": model})
            t["input_tokens"] += input_tokens
            t["cached_tokens"] += cached_tokens
            t["output_tokens"] += output_tokens
            if model:
                t["model"] = model


def record_event_query(kind: str) -> None:
    """kind = 'wait_events' (/events/wait) or 'poll_events' (/events)."""
    with _lock:
        if kind in _usage_events:
            _usage_events[kind] += 1


def usage_stats() -> dict:
    with _lock:
        rows = [dict(r) for r in _usage.values()]
        tasks = sorted(_usage_tasks.values(),
                       key=lambda t: t["task_id"])[-200:]
        events = dict(_usage_events)
    totals = {k: sum(r[k] for r in rows) for k in (
        "reports", "input_tokens", "cached_tokens", "output_tokens")}
    totals.update(events)
    obs = observe_stats()["totals"]
    totals["observes"] = obs["observes"]
    totals["screenshots"] = obs["screenshots"]
    totals["delta_hit_rate"] = obs["delta_hit_rate"]
    return {"totals": totals, "per_agent": rows, "per_task": tasks}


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


# --------------------------------------------- L0 unchanged probe
# A snapshot_id doubles as an L0 probe baseline: remember a digest
# of the decision-relevant desktop state (foreground window, epoch,
# lease, activity, running tasks, cursor). With probe=1 + since=<id>
# an unchanged desktop answers with a ~250B {unchanged:true,
# version, snapshot_id} instead of the full snapshot. Any change
# (or an expired/foreign baseline) falls back to the full response.
_PROBE_TTL_SECONDS = 300.0
_MAX_PROBES = 128
_probes: dict[str, dict] = {}


def remember_probe(snapshot_id: str, digest: str, *,
                   agent_id=None) -> None:
    now = time.time()
    with _lock:
        for k in [k for k, v in _probes.items()
                  if v["expires"] <= now]:
            del _probes[k]
        while len(_probes) >= _MAX_PROBES:
            _probes.pop(next(iter(_probes)))
        _probes[snapshot_id] = {"digest": digest,
                                "agent_id": agent_id,
                                "expires": now + _PROBE_TTL_SECONDS}


def probe_digest(snapshot_id: str | None, *,
                 agent_id=None) -> str | None:
    if not snapshot_id:
        return None
    with _lock:
        rec = _probes.get(snapshot_id)
        if not rec or rec["expires"] <= time.time():
            return None
        if rec["agent_id"] != agent_id:
            return None
        return rec["digest"]

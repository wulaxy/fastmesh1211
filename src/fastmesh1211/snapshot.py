"""One-request desktop snapshot, lean by default (0.10.39).

Over a relay tunnel every request costs a full round trip, so
GET /snapshot returns windows/focus/control/desktop_state/
lease/activity/agent/version + a compact system summary +
compact capabilities in ONE response.
Slim by default: ``windows`` carries only the foreground window
plus ``window_count`` (full list via ``include=windows`` or
``detail=1``/``detail=full``; ``detail=low|standard|high`` stays
the screenshot tier). Nothing is duplicated: elements live once
in ``state_envelope.elements`` (top-level ``elements`` is metadata
only: available/count/truncated/window), and the envelope does
not repeat top-level control/desktop_state/gui_lease.
Heavy sections are on demand via ``include=``:

- ``windows`` — full visible-window list
- ``elements`` / ``screenshot`` — foreground UIA tree / embedded
  standard-tier JPEG (960px q60; ``detail=high`` upgrades,
  explicit ``max_width``/``quality`` always win)
- ``system_detail`` — disks + top_processes inside ``system``
- ``capabilities`` — full feature-flag dict (default is compact:
  snapshot_include + intent lanes/capabilities)
- ``monitors`` — monitor list (default omitted)

Recent events are opt-in too: ``events=N`` (default 0; the
``events`` key stays for compatibility with an empty list).
A successful snapshot implies the service is healthy — do not
chain /health + /snapshot.
"""
from __future__ import annotations

import base64
import json
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from . import __version__
from .activity import manager as activity
from .agents import gui_lease
from .config import current_exchange_dir
from .core import logger, psutil, settings
from .events import bus
from .gui import desktop_state, fresh_state
from .screenshot import _monitors
from .security import identity_from_request, require_auth
from .system import _top_processes_native, _top_processes_psutil
from .windows import enum_windows

router = APIRouter()


def _system_summary(detail: bool = False) -> dict | None:
    if psutil is None:
        return None
    try:
        cpu = psutil.cpu_percent(interval=None)
    except Exception:
        cpu = None
    mem = psutil.virtual_memory()
    out = {
        "cpu_percent": cpu,
        "cpu_count_logical": psutil.cpu_count(logical=True),
        "memory": {"total": mem.total, "available": mem.available,
                   "percent": mem.percent},
        "process_count": len(psutil.pids()),
    }
    if detail:
        disks = []
        for part in psutil.disk_partitions(all=False):
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except Exception:
                continue
            disks.append({"device": part.device,
                          "mountpoint": part.mountpoint,
                          "percent": usage.percent,
                          "free": usage.free})
        try:
            top = _top_processes_native(limit=3)
            if top is None:
                top = _top_processes_psutil(limit=3)
        except Exception:
            top = []
        out["disks"] = disks
        out["top_processes"] = top
    return out


def _event_summary(limit: int) -> dict:
    events = bus.query(since=0, limit=max(1, limit)) if limit > 0 else []
    summary = [{
        "id": e.get("id"),
        "ts": e.get("ts"),
        "source": e.get("source"),
        "type": e.get("type"),
    } for e in events]
    return {"recent": summary, "latest_id": bus.latest_id()}


_INCLUDE_KNOWN = ("windows", "elements", "screenshot",
                  "system_detail", "capabilities", "monitors",
                  "progress")


def _parse_include(include: str | None, screenshot: bool) -> set[str]:
    parts = {p.strip().lower() for p in (include or "").split(",")
             if p.strip()}
    unknown = parts - set(_INCLUDE_KNOWN)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"unknown include: {sorted(unknown)} "
                   f"(known: {list(_INCLUDE_KNOWN)})")
    if screenshot:
        parts.add("screenshot")
    return parts


def _derived_activity():
    try:
        from .protocol import store
        act = store.derived_activity()
    except Exception:
        return None
    if not act:
        return None
    # Slim wire copy: empty/null/false fields carry no decision
    # value and repeat into context on every snapshot.
    return {k: (round(v, 1) if k == "age_seconds"
                and isinstance(v, float) else v)
            for k, v in act.items()
            if v not in (None, "", False, 0)}


def _slim_agent(identity) -> dict | None:
    """Snapshot agent identity: who am I, nothing static.
    Full record (capabilities/expiry/allowed IPs) lives at
    GET /agents/me; repeating it per snapshot is pure cost."""
    if identity is None:
        return None
    out = {"agent_id": identity.agent_id,
           "display_name": identity.display_name,
           "tier": identity.tier}
    if identity.expires_at:
        out["expires_at"] = identity.public()["expires_at"]
    return out


def _slim_desktop_state() -> dict:
    state = desktop_state()
    # foreground_window already sits at top level (and in
    # windows[0] / envelope.window); a third copy is waste.
    return {k: v for k, v in state.items()
            if k != "foreground_window"}


def _progress(full: bool = False):
    # Piggyback shape (default): running tasks only, no output
    # tails, no finished history. Measured 2026-12-18: the old
    # shape (3 finished tasks with tails) was ~4.6KB of a 7.9KB
    # snapshot, repeated into context on every call.
    # include=progress restores tails + recent finishes
    # (finished still tail-free; see tasks.progress_summary).
    try:
        from .tasks import progress_summary
        return progress_summary(limit=3, include_finished=full,
                                tails=full)
    except Exception:
        return {"running": [], "running_count": 0,
                "recent_finished": []}


CAPABILITIES = {
    "snapshot_include": list(_INCLUDE_KNOWN),
    "exec_idempotency": True,
    "gui_idempotency": ["sequence", "launch"],
    "gui_serial_scheduler": True,
    "condition_wait": True,
    "takeover_epoch": True,
    "event_cursor": True,
    "intent_lanes": ["L1", "L2", "L3"],
    "intent_capabilities": [
        "open_app_and_wait", "focus_window", "wait_for",
        "observe_readonly", "fill_form", "copy_reply",
        "activate_element"],
    "multi_agent": True,
    "device_binding": True,
    "task_ownership": True,
    "gui_lease_idle_seconds": 300,
    "gui_fencing": True,
    "instance_id": True,
    "requires_gui_declaration": True,
    "operation_first": True,
    "task_optional": True,
    "derived_activity": True,
    "session_grouping_display_only": True,
    "screenshot_tiers": ["low", "standard", "high"],
    "state_envelope": True,
    "element_refs": True,
    "after_predicates": ["visible", "focused", "text_contains"],
    "structured_errors": True,
    "element_diff": True,
    "act_sequence": True,
    "slim_responses": True,
    "snapshot_windows_default": "foreground",
    "exec_output_head_tail_chars": 2048,
    "progress": True,
    "exec_command_alias": True,
}

# Default capabilities: only what steers the next call. The full
# flag dict is include=capabilities.
CAPABILITIES_COMPACT = {
    "snapshot_include": list(_INCLUDE_KNOWN),
    "intent_lanes": CAPABILITIES["intent_lanes"],
}


_FILTER_KEYS = ("role", "name_contains", "visible", "enabled")


def _has_filters(filters: dict | None) -> bool:
    return bool(filters) and any(filters.get(k) is not None
                                 for k in _FILTER_KEYS)


def _element_visible(el: dict) -> bool:
    rect = el.get("rect") or {}
    return (not el.get("offscreen")
            and (rect.get("width") or 0) > 0
            and (rect.get("height") or 0) > 0)


def _filter_elements(elements: list[dict], filters: dict) -> list[dict]:
    """Semantic candidate filter (P1). Matches full text before
    any truncation; role tolerates a trailing "Control", name_contains
    is a case-insensitive substring; visible needs on-screen rect."""
    role = filters.get("role")
    needle = filters.get("name_contains")
    visible = filters.get("visible")
    enabled = filters.get("enabled")
    if role is not None:
        role = str(role).strip().lower()
        if role.endswith("control"):
            role = role[:-7]
    if needle is not None:
        needle = str(needle).lower()
    out = []
    for el in elements:
        ctype = str(el.get("control_type") or "").lower()
        if role is not None and ctype != role:
            continue
        if needle is not None and needle not in str(
                el.get("name") or "").lower():
            continue
        if visible is not None and _element_visible(el) != bool(visible):
            continue
        if enabled is not None and bool(el.get("enabled")) != bool(enabled):
            continue
        out.append(el)
    return out


@router.get("/snapshot", dependencies=[Depends(require_auth)])
def snapshot(request: Request,
             events: int = Query(default=0, ge=0, le=50),
             screenshot: bool = Query(default=False),
             include: str | None = Query(default=None),
             elements_depth: int = Query(default=6, ge=0, le=12),
             elements_max: int = Query(default=300, ge=1, le=2000),
             detail: str | None = Query(default=None),
             quality: int | None = Query(default=None),
             max_width: int | None = Query(default=None),
             since: str | None = Query(default=None)):
    """Lean one-round-trip snapshot: foreground window +
    window_count (include=windows or detail=1 for the full list),
    focus, control
    (epoch), desktop_state, GUI lease, derived activity, agent,
    version, compact system/capabilities.
    include=elements,screenshot is the one-call observe step
    (standard screenshot tier 960px q60; detail=high or explicit
    max_width/quality upgrades). include=system_detail adds
    disks/top_processes, include=capabilities the full flag
    dict, include=monitors the monitor list; events=N adds
    recent events (default 0). Success implies health."""
    return _build_snapshot(
        request, events=events, screenshot=screenshot, include=include,
        elements_depth=elements_depth, elements_max=elements_max,
        detail=detail, quality=quality, max_width=max_width,
        since=since, filters=None)


def _build_snapshot(request: Request, *,
                    events: int = 0,
                    screenshot: bool = False,
                    include: str | None = None,
                    elements_depth: int = 6,
                    elements_max: int = 300,
                    detail: str | None = None,
                    quality: int | None = None,
                    max_width: int | None = None,
                    since: str | None = None,
                    filters: dict | None = None) -> dict:
    wanted = _parse_include(include, screenshot)
    # detail=1/full = full windows (detail=low|standard|high is
    # the screenshot tier and does not widen the snapshot).
    full_windows = "windows" in wanted or str(detail or "").lower() \
        in ("1", "full", "true")
    shot_detail = None if str(detail or "").lower() in (
        "1", "full", "true") else detail
    state = fresh_state()
    try:
        windows = enum_windows(include_hidden=False)
    except Exception:
        windows = []
    identity = identity_from_request(request)
    out = {
        "ok": True,
        "version": __version__,
        "server_time": time.time(),
        "control": activity.control_state(),
        "foreground_window": state["foreground_window"],
        "cursor": state["cursor"],
        # Slim default: foreground entry only + count. The full
        # list is include=windows / detail=1 (same key, same type).
        "windows": windows if full_windows else [
            w for w in windows if w.get("foreground")][:1]
            or ([state["foreground_window"]]
                if state["foreground_window"] else []),
        "window_count": len(windows),
        "system": _system_summary(
            detail="system_detail" in wanted),
        "events": _event_summary(events),
        "desktop_state": _slim_desktop_state(),
        "capabilities": (CAPABILITIES
                         if "capabilities" in wanted
                         else CAPABILITIES_COMPACT),
        "agent": _slim_agent(identity),
        "gui_lease": gui_lease.current(),
        "activity": _derived_activity(),
        "exchange_dir": str(current_exchange_dir(settings)),
        # Long-operation progress piggyback (0.10.48): running
        # exec tasks with elapsed/last-activity/stuck, so one
        # snapshot answers "is it stuck?" without a second call.
        # Slim by default (no tails/finished history);
        # include=progress for the full shape.
        "progress": _progress(full="progress" in wanted),
    }
    if "monitors" in wanted:
        out["monitors"] = _monitors()
    from . import state as state_mod
    snap_id = state_mod.new_snapshot_id()
    elements_payload = None
    if "elements" in wanted:
        from .uia import foreground_elements

        elements_payload = foreground_elements(
            max_depth=elements_depth, max_elements=elements_max,
            snapshot_id=snap_id,
            epoch=(out["control"] or {}).get("epoch"),
            agent_id=identity.agent_id if identity else None)
        # Metadata only; the list itself lives once in
        # state_envelope.elements (no duplicate copy). The window
        # already sits in envelope.window + foreground_window.
        out["elements"] = {
            k: v for k, v in elements_payload.items()
            if k not in ("elements", "window")}
    if "screenshot" in wanted:
        # Reuse the screenshot route's capture/encode path; embed
        # base64 so state and image arrive atomically (one RTT).
        from .screenshot import screenshot as capture

        resp = capture(format="jpeg", detail=shot_detail,
                       quality=quality, max_width=max_width,
                       monitor=1, x=None, y=None, width=None,
                       height=None, roi=None, roi_pad=24)
        out["screenshot"] = {
            "format": "jpeg",
            "base64": base64.b64encode(resp.body).decode("ascii"),
        }
    full_elements = (elements_payload or {}).get("elements", [])
    env_window = (elements_payload or {}).get("window") \
        or out["foreground_window"]
    trunc = bool((elements_payload or {}).get("truncated"))
    filtered = _has_filters(filters)
    extra_diff: dict = {}
    if filtered:
        # Semantic query: candidates only, never a tree dump. A
        # filtered observation never becomes a since baseline;
        # with since it wins over the delta (mode=filtered).
        env_elements = _filter_elements(full_elements, filters or {})
        mode, removed = "filtered", []
        extra_diff["matched"] = len(env_elements)
    else:
        mode, env_elements, removed = state_mod.diff_elements(
            since, env_window, full_elements,
            agent_id=identity.agent_id if identity else None,
            truncated=trunc, depth=elements_depth,
            max_elements=elements_max)
        if "elements" in wanted:
            state_mod.remember_snapshot(
                snap_id, env_window, full_elements,
                agent_id=identity.agent_id if identity else None,
                truncated=trunc, depth=elements_depth,
                max_elements=elements_max)
    extra_diff.update({
        "diff_mode": mode,
        "reset": bool(since) and mode in ("full", "filtered"),
        "removed_keys": removed,
        "elements_total": len(full_elements)})
    out["state_envelope"] = state_mod.envelope(
        snapshot_id=snap_id,
        window=state_mod.slim_window(env_window),
        elements=state_mod.slim_elements(env_elements),
        base_snapshot_id=since if mode == "delta" else None,
        truncated=trunc,
        status="observed",
        extra_diff=extra_diff)
    # No extra={control,desktop_state,gui_lease}:
    # those already sit at top level; repeating them in the
    # envelope only burned tokens.
    out["snapshot_id"] = snap_id
    if "elements" in wanted:
        state_mod.record_observe(
            identity.agent_id if identity else None, mode,
            returned=len(env_elements),
            total=len(full_elements),
            payload_bytes=len(json.dumps(
                out["state_envelope"]["elements"],
                ensure_ascii=False).encode("utf-8")),
            screenshot="screenshot" in wanted,
            reset=extra_diff["reset"])
    logger.info("snapshot windows=%d events=%d include=%s",
                len(windows), events, sorted(wanted))
    return out


@router.get("/observe", dependencies=[Depends(require_auth)])
def observe(request: Request,
            screenshot_tier: str = Query(default="none"),
            elements_depth: int = Query(default=6, ge=0, le=12),
            elements_max: int = Query(default=300, ge=1, le=2000),
            quality: int | None = Query(default=None),
            max_width: int | None = Query(default=None),
            since: str | None = Query(default=None),
            include: str | None = Query(default=None),
            role: str | None = Query(default=None),
            name_contains: str | None = Query(default=None),
            visible: bool | None = Query(default=None),
            enabled: bool | None = Query(default=None)):
    """Unified one-call observe (0.10.44): state envelope +
    windows/focus/control/lease/activity +
    foreground elements with element_refs. Screenshot NOT
    default: screenshot_tier=low|standard|high on demand.
    Optional semantic filters (role/name_contains/visible/enabled)
    return matching candidates only; filtered observations never
    become a since baseline."""
    tier = (screenshot_tier or "none").strip().lower()
    if tier not in ("none", "low", "standard", "high"):
        raise HTTPException(
            status_code=400,
            detail="screenshot_tier must be none, low, standard or high")
    parts = {p.strip() for p in (include or "").split(",") if p.strip()}
    parts.add("elements")
    if tier != "none":
        parts.add("screenshot")
    return _build_snapshot(
        request, events=0, screenshot=False,
        include=",".join(sorted(parts)),
        elements_depth=elements_depth, elements_max=elements_max,
        detail=None if tier == "none" else tier,
        quality=quality, max_width=max_width, since=since,
        filters={"role": role, "name_contains": name_contains,
                 "visible": visible, "enabled": enabled})

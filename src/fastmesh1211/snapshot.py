"""One-request desktop snapshot.

Over a relay tunnel every request costs a full round trip
(measured 0.33-0.66s), so "system + windows + control state +
recent events" as four calls is seconds of pure latency.
GET /snapshot returns the lean summary in one response.  No
screenshot by default (bandwidth); ``?screenshot=1`` embeds a
small JPEG as base64 for agents that want state+image atomically.

0.10.28: ``?include=elements,screenshot`` composes the heavy
sections explicitly (elements = lean UIA tree of the foreground
window), so the agent's main observe loop — screenshot + windows +
elements + epoch — is ONE round trip instead of three.  The
response also carries ``desktop_state`` (folded in from the removed
GET /gui/state) and ``capabilities`` (version + feature flags, so
an agent can adapt without probing endpoints).
"""
from __future__ import annotations

import base64
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from . import __version__
from .activity import manager as activity
from .agents import gui_lease
from .core import logger, psutil
from .events import bus
from .gui import desktop_state, fresh_state
from .screenshot import _monitors
from .security import identity_from_request, require_token
from .system import _top_processes_native, _top_processes_psutil
from .windows import enum_windows

router = APIRouter()


def _system_summary() -> dict | None:
    if psutil is None:
        return None
    try:
        cpu = psutil.cpu_percent(interval=None)
    except Exception:
        cpu = None
    mem = psutil.virtual_memory()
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
    return {
        "cpu_percent": cpu,
        "cpu_count_logical": psutil.cpu_count(logical=True),
        "memory": {"total": mem.total, "available": mem.available,
                   "percent": mem.percent},
        "disks": disks,
        "process_count": len(psutil.pids()),
        "top_processes": top,
    }


def _event_summary(limit: int) -> dict:
    events = bus.query(since=0, limit=max(1, limit)) if limit > 0 else []
    summary = [{
        "id": e.get("id"),
        "ts": e.get("ts"),
        "source": e.get("source"),
        "type": e.get("type"),
    } for e in events]
    return {"recent": summary, "latest_id": bus.latest_id()}


_INCLUDE_KNOWN = ("elements", "screenshot")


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
        return store.derived_activity()
    except Exception:
        return None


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
    "per_agent_tokens": True,
    "task_ownership": True,
    "gui_lease_idle_seconds": 300,
    "gui_fencing": True,
    "instance_id": True,
    "requires_gui_declaration": True,
    "operation_first": True,
    "task_optional": True,
    "derived_activity": True,
    "session_grouping_display_only": True,
}


@router.get("/snapshot", dependencies=[Depends(require_token)])
def snapshot(request: Request,
             events: int = Query(default=5, ge=0, le=50),
             screenshot: bool = Query(default=False),
             include: str | None = Query(default=None),
             elements_depth: int = Query(default=6, ge=0, le=12),
             elements_max: int = Query(default=300, ge=1, le=2000),
             max_width: int = Query(default=1280, ge=160, le=3840)):
    """System summary + visible windows + control state (with
    epoch) + desktop state + foreground/cursor + recent software
    events, in one round trip.  ``include=elements,screenshot``
    adds the foreground window's UIA tree and a small JPEG.
    Start GUI work from this instead of chaining /system +
    /gui/windows + /gui/control-state + /events."""
    wanted = _parse_include(include, screenshot)
    state = fresh_state()
    try:
        windows = enum_windows(include_hidden=False)
    except Exception:
        windows = []
    out = {
        "ok": True,
        "version": __version__,
        "server_time": time.time(),
        "control": activity.control_state(),
        "foreground_window": state["foreground_window"],
        "cursor": state["cursor"],
        "windows": windows,
        "window_count": len(windows),
        "monitors": _monitors(),
        "system": _system_summary(),
        "events": _event_summary(events),
        "desktop_state": desktop_state(),
        "capabilities": CAPABILITIES,
        "agent": (identity_from_request(request).public()
                  if identity_from_request(request) else None),
        "gui_lease": gui_lease.current(),
        "activity": _derived_activity(),
    }
    if "elements" in wanted:
        from .uia import foreground_elements

        out["elements"] = foreground_elements(
            max_depth=elements_depth, max_elements=elements_max)
    if "screenshot" in wanted:
        # Reuse the screenshot route's capture/encode path; embed
        # base64 so state and image arrive atomically (one RTT).
        from .screenshot import screenshot as capture

        resp = capture(format="jpeg", quality=70, max_width=max_width,
                       monitor=1, x=None, y=None, width=None, height=None)
        out["screenshot"] = {
            "format": "jpeg",
            "base64": base64.b64encode(resp.body).decode("ascii"),
        }
    logger.info("snapshot windows=%d events=%d include=%s",
                len(windows), events, sorted(wanted))
    return out

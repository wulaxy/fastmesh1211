"""One-request desktop snapshot, lean by default (0.10.39).

Over a relay tunnel every request costs a full round trip, so
GET /snapshot returns windows/focus/control/desktop_state/
lease/activity/agent/version + a compact system summary +
compact capabilities + mailbox unread count in ONE response.
Heavy sections are on demand via ``include=``:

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


_INCLUDE_KNOWN = ("elements", "screenshot", "system_detail",
                  "capabilities", "monitors")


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


def _progress():
    try:
        from .tasks import progress_summary
        return progress_summary(limit=3)
    except Exception:
        return {"running": [], "running_count": 0,
                "recent_finished": []}


def _mailbox_unread(agent_id: str | None) -> int:
    try:
        from .mailbox import store as mailbox_store
        return mailbox_store.unread_count(agent_id)
    except Exception:
        return 0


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
    "progress": True,
    "exec_command_alias": True,
}

# Default capabilities: only what steers the next call. The full
# flag dict is include=capabilities.
CAPABILITIES_COMPACT = {
    "snapshot_include": list(_INCLUDE_KNOWN),
    "intent_lanes": CAPABILITIES["intent_lanes"],
    "intent_capabilities": CAPABILITIES["intent_capabilities"],
    "operation_first": True,
    "task_optional": True,
}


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
    """Lean one-round-trip snapshot: windows, focus, control
    (epoch), desktop_state, GUI lease, derived activity, agent,
    version, compact system/capabilities, mailbox_unread.
    include=elements,screenshot is the one-call observe step
    (standard screenshot tier 960px q60; detail=high or explicit
    max_width/quality upgrades). include=system_detail adds
    disks/top_processes, include=capabilities the full flag
    dict, include=monitors the monitor list; events=N adds
    recent events (default 0). Success implies health."""
    wanted = _parse_include(include, screenshot)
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
        "windows": windows,
        "window_count": len(windows),
        "system": _system_summary(
            detail="system_detail" in wanted),
        "events": _event_summary(events),
        "desktop_state": desktop_state(),
        "capabilities": (CAPABILITIES
                         if "capabilities" in wanted
                         else CAPABILITIES_COMPACT),
        "agent": identity.public() if identity else None,
        "gui_lease": gui_lease.current(),
        "activity": _derived_activity(),
        "mailbox_unread": _mailbox_unread(
            identity.agent_id if identity else None),
        "exchange_dir": str(current_exchange_dir(settings)),
        # Long-operation progress piggyback (0.10.48): running
        # exec tasks with elapsed/last-activity/stuck, so one
        # snapshot answers "is it stuck?" without a second call.
        "progress": _progress(),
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
        out["elements"] = elements_payload
    if "screenshot" in wanted:
        # Reuse the screenshot route's capture/encode path; embed
        # base64 so state and image arrive atomically (one RTT).
        from .screenshot import screenshot as capture

        resp = capture(format="jpeg", detail=detail,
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
    out["state_envelope"] = state_mod.envelope(
        snapshot_id=snap_id,
        window=env_window,
        elements=env_elements,
        base_snapshot_id=since if mode == "delta" else None,
        truncated=trunc,
        status="observed",
        extra_diff={"diff_mode": mode,
                    "reset": bool(since) and mode == "full",
                    "removed_keys": removed,
                    "elements_total": len(full_elements)},
        extra={"control": out["control"],
               "desktop_state": out["desktop_state"],
               "gui_lease": out["gui_lease"],
               "mailbox_unread": out["mailbox_unread"]})
    out["snapshot_id"] = snap_id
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
            since: str | None = Query(default=None)):
    """Unified one-call observe (0.10.44): state envelope +
    windows/focus/control/lease/activity/mailbox_unread +
    foreground elements with element_refs. Screenshot NOT
    default: screenshot_tier=low|standard|high on demand."""
    tier = (screenshot_tier or "none").strip().lower()
    if tier not in ("none", "low", "standard", "high"):
        raise HTTPException(
            status_code=400,
            detail="screenshot_tier must be none, low, standard or high")
    include = "elements" + (",screenshot" if tier != "none" else "")
    out = snapshot(request, events=0, screenshot=False,
                    include=include, elements_depth=elements_depth,
                    elements_max=elements_max,
                    detail=None if tier == "none" else tier,
                    quality=quality, max_width=max_width, since=since)
    out.pop("elements", None)  # envelope carries them once
    return out

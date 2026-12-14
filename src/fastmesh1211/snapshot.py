"""One-request desktop snapshot.

Over a relay tunnel every request costs a full round trip
(measured 0.33-0.66s), so "system + windows + control state +
recent events" as four calls is seconds of pure latency.
GET /snapshot returns the lean summary in one response.  No
screenshot by default (bandwidth); ``?screenshot=1`` embeds a
small JPEG as base64 for agents that want state+image atomically.
"""
from __future__ import annotations

import base64
import time

from fastapi import APIRouter, Depends, Query

from . import __version__
from .activity import manager as activity
from .core import logger, psutil
from .events import bus
from .gui import fresh_state
from .screenshot import _monitors
from .security import require_token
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


@router.get("/snapshot", dependencies=[Depends(require_token)])
def snapshot(events: int = Query(default=5, ge=0, le=50),
             screenshot: bool = Query(default=False),
             max_width: int = Query(default=1280, ge=160, le=3840)):
    """System summary + visible windows + control state (with
    epoch) + foreground/cursor + recent software events, in one
    round trip.  Start GUI work from this instead of chaining
    /system + /gui/windows + /gui/control-state + /events."""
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
    }
    if screenshot:
        # Reuse the screenshot route's capture/encode path; embed
        # base64 so state and image arrive atomically (one RTT).
        from .screenshot import screenshot as capture

        resp = capture(format="jpeg", quality=70, max_width=max_width,
                       monitor=1, x=None, y=None, width=None, height=None)
        out["screenshot"] = {
            "format": "jpeg",
            "base64": base64.b64encode(resp.body).decode("ascii"),
        }
    logger.info("snapshot windows=%d events=%d screenshot=%s",
                len(windows), events, screenshot)
    return out

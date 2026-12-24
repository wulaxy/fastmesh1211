"""Condition wait: long-poll until a desktop condition holds.

Replaces agent-side polling loops (each poll = one tunnel round
trip, ~0.33-0.66s, plus the agent's own think time between polls).
POST /wait {condition: {...}, timeout} blocks server-side and
returns the moment the condition is met, or timed_out=true.

Conditions:
- window_exists {title_contains?, process?, hwnd?}
- window_gone   {title_contains?, process?, hwnd?}
- window_title  {title_contains, hwnd?/process?} (a matching window
  whose title contains the text; same matcher as window_exists but
  kept explicit for readability in agent plans)
- element_exists {name?, automation_id?, control_type?} in the
  foreground window's UIA tree (bounded walk)
- event {since?, source?, type?} software event via the event bus
- control_state {state: normal|user_takeover|resuming}

Timeout is bounded (0..120s).  Window/control checks poll locally
every 200ms (enum_windows is ~2ms); events wake on ingest.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .activity import manager as activity
from .core import logger
from .events import bus
from .gui import fresh_state
from .security import require_auth
from .windows import enum_windows

router = APIRouter()

_KINDS = ("window_exists", "window_gone", "window_title",
          "element_exists", "event", "control_state")
_POLL_SECONDS = 0.2


class WaitRequest(BaseModel):
    condition: dict
    timeout: float = Field(default=30.0, ge=0, le=120)


def _window_match(cond: dict) -> dict | None:
    title = (cond.get("title_contains") or "").lower()
    process = (cond.get("process") or "").lower()
    hwnd = cond.get("hwnd")
    for win in enum_windows(include_hidden=True):
        if hwnd is not None and win["hwnd"] != hwnd:
            continue
        if title and title not in win["title"].lower():
            continue
        if process and process not in win["process"].lower():
            continue
        return win
    return None


def _check(cond: dict) -> tuple[bool, dict]:
    """(met, detail).  Raises HTTPException on a malformed condition."""
    kind = cond.get("kind")
    if kind in ("window_exists", "window_title"):
        if not (cond.get("title_contains") or cond.get("process")
                or cond.get("hwnd") is not None):
            raise HTTPException(
                status_code=400,
                detail=f"{kind} needs title_contains, process or hwnd")
        win = _window_match(cond)
        return win is not None, {"window": win}
    if kind == "window_gone":
        if not (cond.get("title_contains") or cond.get("process")
                or cond.get("hwnd") is not None):
            raise HTTPException(
                status_code=400,
                detail="window_gone needs title_contains, process or hwnd")
        win = _window_match(cond)
        return win is None, {"window": win}
    if kind == "element_exists":
        if not (cond.get("name") or cond.get("automation_id")
                or cond.get("control_type")):
            raise HTTPException(
                status_code=400,
                detail="element_exists needs name, automation_id "
                       "or control_type")
        from .uia import foreground_elements, matches

        tree = foreground_elements(
            max_depth=int(cond.get("max_depth", 8)),
            max_elements=int(cond.get("max_elements", 1000)))
        if not tree.get("available"):
            return False, {"elements_error": tree.get("error")}
        for info in tree["elements"]:
            if matches(info, name=cond.get("name"),
                       name_contains=True,
                       automation_id=cond.get("automation_id"),
                       control_type=cond.get("control_type")):
                return True, {"element": info, "window": tree["window"]}
        return False, {"window": tree["window"],
                       "elements_seen": tree["count"]}
    if kind == "control_state":
        wanted = cond.get("state")
        if wanted not in ("normal", "user_takeover", "resuming"):
            raise HTTPException(
                status_code=400,
                detail="control_state.state must be normal, "
                       "user_takeover or resuming")
        state = activity.control_state()
        return state["state"] == wanted, {"control": state}
    raise HTTPException(
        status_code=400,
        detail=f"unknown condition kind: {kind!r} (want one of {_KINDS})")


def validate_condition(cond) -> dict:
    """Shape-check a condition without touching the desktop.
    Shared by POST /wait and composite act_sequence wait steps."""
    if not isinstance(cond, dict) or cond.get("kind") not in _KINDS:
        raise HTTPException(
            status_code=400,
            detail=f"condition.kind must be one of {_KINDS}")
    kind = cond["kind"]
    if kind in ("window_exists", "window_title", "window_gone"):
        if not (cond.get("title_contains") or cond.get("process")
                or cond.get("hwnd") is not None):
            raise HTTPException(
                status_code=400,
                detail=f"{kind} needs title_contains, process or hwnd")
    elif kind == "element_exists":
        if not (cond.get("name") or cond.get("automation_id")
                or cond.get("control_type")):
            raise HTTPException(
                status_code=400,
                detail="element_exists needs name, automation_id "
                       "or control_type")
    elif kind == "control_state":
        if cond.get("state") not in ("normal", "user_takeover",
                                     "resuming"):
            raise HTTPException(
                status_code=400,
                detail="control_state.state must be normal, "
                       "user_takeover or resuming")
    return cond


def wait_for(cond: dict, timeout: float) -> dict:
    """Block until cond holds or timeout; shared by route + tests."""
    validate_condition(cond)
    timeout = max(0.0, min(120.0, float(timeout)))
    t0 = time.monotonic()
    deadline = t0 + timeout
    if cond["kind"] == "event":
        since = int(cond.get("since") or 0)
        if since == 0:
            since = bus.latest_id()
        events = bus.wait(since=since, source=cond.get("source"),
                          type=cond.get("type"), timeout=timeout)
        return {"ok": bool(events), "met": bool(events),
                "timed_out": not events, "kind": "event",
                "events": events, "latest_id": bus.latest_id(),
                "waited_ms": int((time.monotonic() - t0) * 1000),
                "state": fresh_state()}
    while True:
        met, detail = _check(cond)
        if met:
            return {"ok": True, "met": True, "timed_out": False,
                    "kind": cond["kind"], **detail,
                    "waited_ms": int((time.monotonic() - t0) * 1000),
                    "state": fresh_state()}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"ok": False, "met": False, "timed_out": True,
                    "kind": cond["kind"], **detail,
                    "waited_ms": int((time.monotonic() - t0) * 1000),
                    "state": fresh_state()}
        time.sleep(min(_POLL_SECONDS, remaining))


@router.post("/wait", dependencies=[Depends(require_auth)])
def wait_condition(req: WaitRequest):
    """Long-poll a desktop condition instead of polling round trips.

    Returns as soon as the condition holds (met=true, with the
    matching window/element/events) or after timeout
    (timed_out=true).  See module docstring for condition kinds."""
    result = wait_for(req.condition, req.timeout)
    logger.info("wait kind=%s met=%s waited_ms=%d",
                result["kind"], result["met"], result["waited_ms"])
    return result

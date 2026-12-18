"""Windows UI Automation element enumeration and actions.

Uses the lightweight ``uiautomation`` package (pure Python over the UIA
COM API via comtypes) when available. Importing this module is safe on
non-Windows platforms; the endpoints return 501 there.

Normal-integrity limitation: elements of an elevated (admin) window may
be unreadable or refuse Invoke/SetFocus (UIPI). We detect a higher
integrity target up front and return a clear 403 instead of a cryptic
COM failure, and we never try to bypass it.
"""
from __future__ import annotations

import ctypes
import sys

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from . import win_input
from .activity import manager as activity
from .activity import require_agent_control
from .core import logger
from .lifecycle import gui_serial
from .security import require_auth
from .windows import enum_windows, window_info

router = APIRouter()

MAX_DEPTH_LIMIT = 12
MAX_ELEMENTS_LIMIT = 2000


def _load_uia():
    if sys.platform != "win32":
        raise HTTPException(status_code=501,
                            detail="UI Automation is only available on Windows")
    try:
        import uiautomation as auto
    except Exception as exc:  # pragma: no cover - Windows-only dependency
        raise HTTPException(
            status_code=501,
            detail=f"uiautomation package unavailable: {exc}") from exc
    return auto


# --------------------------------------------------------------- integrity

def _integrity_level(pid: int) -> int | None:
    """Mandatory integrity RID of a process, or None if unreadable."""
    if sys.platform != "win32" or not pid:
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        TOKEN_QUERY = 0x0008
        TokenIntegrityLevel = 25
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            token = ctypes.c_void_p()
            if not advapi32.OpenProcessToken(handle, TOKEN_QUERY,
                                             ctypes.byref(token)):
                return None
            try:
                needed = ctypes.wintypes.DWORD()
                advapi32.GetTokenInformation(token, TokenIntegrityLevel,
                                             None, 0, ctypes.byref(needed))
                if not needed.value:
                    return None
                buf = ctypes.create_string_buffer(needed.value)
                if not advapi32.GetTokenInformation(
                        token, TokenIntegrityLevel, buf, needed.value,
                        ctypes.byref(needed)):
                    return None
                # TOKEN_MANDATORY_LABEL: { PSID Label.Sid; DWORD Attributes }
                sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
                count = ctypes.cast(
                    sid + 1, ctypes.POINTER(ctypes.c_ubyte))[0]
                rid = ctypes.cast(
                    sid + 8 + 4 * (count - 1),
                    ctypes.POINTER(ctypes.wintypes.DWORD))[0]
                return int(rid)
            finally:
                kernel32.CloseHandle(token)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _check_not_elevated(pid: int) -> None:
    """403 with a clear message if the target runs above our integrity."""
    import os
    target = _integrity_level(pid)
    ours = _integrity_level(os.getpid())
    if target is not None and ours is not None and target > ours:
        raise HTTPException(
            status_code=403,
            detail=("target window belongs to an elevated (admin) process; "
                    "a normal-integrity service cannot read or drive its "
                    "UI elements (UIPI). Ask the user to minimise it or "
                    "interact with it manually."))


# --------------------------------------------------------------- elements

def _rect_dict(rect) -> dict | None:
    try:
        left, top = int(rect.left), int(rect.top)
        right, bottom = int(rect.right), int(rect.bottom)
    except Exception:
        return None
    if right <= left or bottom <= top:
        return {"x": left, "y": top, "width": max(0, right - left),
                "height": max(0, bottom - top)}
    return {"x": left, "y": top, "width": right - left,
            "height": bottom - top}


def element_info(control, depth: int, include_value: bool = False) -> dict:
    """Serialise one UIA control. Defensive: any property may throw."""
    def safe(fn, default=None):
        try:
            return fn()
        except Exception:
            return default

    raw_type = safe(lambda: control.ControlTypeName, "") or ""
    # uiautomation names types "ButtonControl"; expose the UIA name.
    control_type = raw_type[:-7] if raw_type.endswith("Control") else raw_type
    info = {
        "name": safe(lambda: control.Name, "") or "",
        "control_type": control_type,
        "automation_id": safe(lambda: control.AutomationId, "") or "",
        "class_name": safe(lambda: control.ClassName, "") or "",
        "rect": _rect_dict(safe(lambda: control.BoundingRectangle)),
        "enabled": bool(safe(lambda: control.IsEnabled, False)),
        "offscreen": bool(safe(lambda: control.IsOffscreen, False)),
        "has_keyboard_focus": bool(
            safe(lambda: control.HasKeyboardFocus, False)),
        "depth": depth,
    }
    if include_value:
        value = None
        pattern = safe(lambda: control.GetValuePattern())
        if pattern is not None:
            value = safe(lambda: pattern.Value)
        info["value"] = value
    return info


def walk_elements(root, max_depth: int, max_elements: int,
                  include_value: bool = False, stop_when=None):
    """Breadth-limited DFS. Returns (elements, truncated).

    Each entry pairs the serialised info with the live control so action
    endpoints can act on a match without re-searching.
    """
    out: list[tuple[dict, object]] = []
    truncated = False
    stack = [(root, 0)]
    while stack:
        control, depth = stack.pop()
        if len(out) >= max_elements:
            truncated = True
            break
        info = element_info(control, depth, include_value)
        out.append((info, control))
        if stop_when is not None and stop_when(info):
            break
        if depth >= max_depth:
            continue
        try:
            children = control.GetChildren()
        except Exception:
            children = []
        # Reverse so traversal order matches visual/document order.
        for child in reversed(children or []):
            stack.append((child, depth + 1))
    return out, truncated


def matches(info: dict, *, name: str | None, name_contains: bool,
            automation_id: str | None, control_type: str | None) -> bool:
    if automation_id is not None and info["automation_id"] != automation_id:
        return False
    if control_type is not None:
        wanted = control_type.lower()
        if wanted.endswith("control"):
            wanted = wanted[:-7]
        if info["control_type"].lower() != wanted:
            return False
    if name is not None:
        if name_contains:
            if name.lower() not in info["name"].lower():
                return False
        elif info["name"] != name:
            return False
    return True


def _resolve_window(hwnd: int | None, title_contains: str | None,
                    process: str | None) -> dict:
    """Reuse the GUI window enumeration to pick the target window."""

    if hwnd is not None:
        if sys.platform == "win32" and ctypes.windll.user32.IsWindow(hwnd):
            return window_info(hwnd)
        raise HTTPException(status_code=404, detail="window not found")
    if not title_contains and not process:
        raise HTTPException(
            status_code=400,
            detail="provide hwnd, title_contains or process")
    pool = enum_windows(include_hidden=True)
    if title_contains:
        needle = title_contains.lower()
        pool = [w for w in pool if needle in w["title"].lower()]
    if process:
        proc = process.lower()
        exact = [w for w in pool if w["process"].lower() == proc]
        pool = exact or [w for w in pool if proc in w["process"].lower()]
    pool.sort(key=lambda w: (not w["visible"], w["minimized"]))
    if not pool:
        raise HTTPException(status_code=404, detail="window not found")
    return pool[0]


def _root_control(auto, window: dict):
    _check_not_elevated(window.get("pid") or 0)
    try:
        control = auto.ControlFromHandle(window["hwnd"])
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"UI Automation could not attach to window: {exc}"
        ) from exc
    if control is None:
        raise HTTPException(
            status_code=500,
            detail="UI Automation returned no root element for window")
    return control


@router.get("/gui/elements", dependencies=[Depends(require_auth)])
def gui_elements(
    hwnd: int | None = Query(default=None),
    title_contains: str | None = Query(default=None),
    process: str | None = Query(default=None),
    max_depth: int = Query(default=6),
    max_elements: int = Query(default=300),
    include_value: bool = Query(default=False),
    name: str | None = Query(default=None),
    automation_id: str | None = Query(default=None),
    control_type: str | None = Query(default=None),
):
    auto = _load_uia()
    max_depth = max(0, min(MAX_DEPTH_LIMIT, int(max_depth)))
    max_elements = max(1, min(MAX_ELEMENTS_LIMIT, int(max_elements)))
    window = _resolve_window(hwnd, title_contains, process)
    root = _root_control(auto, window)
    stop = None
    if automation_id is not None:
        stop = lambda info: info["automation_id"] == automation_id  # noqa: E731
    pairs, truncated = walk_elements(root, max_depth, max_elements,
                                     include_value, stop_when=stop)
    elements = [info for info, _ in pairs]
    if name is not None or automation_id is not None or control_type:
        elements = [e for e in elements if matches(
            e, name=name, name_contains=True,
            automation_id=automation_id, control_type=control_type)]
    logger.info("gui elements hwnd=%d count=%d truncated=%s",
                window["hwnd"], len(elements), truncated)
    return {"window": window, "elements": elements,
            "count": len(elements), "truncated": truncated,
            "max_depth": max_depth, "max_elements": max_elements}


class ElementAction(BaseModel):
    element_ref: str | None = None
    after: dict | None = None
    wait_ms: int = 0
    hwnd: int | None = None
    # HWND-reuse guard, same as /gui/focus.
    expected_pid: int | None = None
    expected_process: str | None = None
    title_contains: str | None = None
    process: str | None = None
    name: str | None = None
    name_contains: bool = False
    automation_id: str | None = None
    control_type: str | None = None
    max_depth: int = 8
    max_elements: int = 1000
    expected_epoch: int | None = None
    verify: dict | None = None
    verify_timeout: float = 5.0


def _find_element(req: ElementAction):
    if req.element_ref:
        return _find_by_ref(req)
    if req.name is None and req.automation_id is None and not req.control_type:
        raise HTTPException(
            status_code=400,
            detail="provide name, automation_id or control_type")
    auto = _load_uia()
    window = _resolve_window(req.hwnd, req.title_contains, req.process)
    if req.hwnd is not None and (
            (req.expected_pid is not None
             and window["pid"] != req.expected_pid)
            or (req.expected_process
                and window["process"].lower()
                != req.expected_process.lower())):
        raise HTTPException(status_code=409, detail={
            "ok": False, "code": "HWND_REUSED",
            "message": "hwnd now belongs to a different process",
            "instruction": "窗口句柄已被回收复用，重新 snapshot/windows "
                           "确认目标窗口后再操作。",
            "window": window})
    root = _root_control(auto, window)
    pairs, _ = walk_elements(
        root,
        max(0, min(MAX_DEPTH_LIMIT, int(req.max_depth))),
        max(1, min(MAX_ELEMENTS_LIMIT, int(req.max_elements))),
        include_value=False)
    found = [(info, ctl) for info, ctl in pairs if matches(
        info, name=req.name, name_contains=req.name_contains,
        automation_id=req.automation_id, control_type=req.control_type)]
    if not found:
        raise HTTPException(status_code=404, detail="element not found")
    if len(found) > 1:
        raise HTTPException(status_code=409, detail={
            "ok": False, "code": "AMBIGUOUS_TARGET",
            "message": f"{len(found)} elements match; refine the criteria",
            "candidates": [info for info, _ in found[:20]],
            "recovery": "pick from candidates by refining "
                        "name/automation_id/control_type; "
                        "never guess among matches",
        })
    # Value pattern is only fetched for the single matched element,
    # not for every node in the tree.
    info = element_info(found[0][1], found[0][0]["depth"],
                        include_value=True)
    return window, info, found[0][1]


def _find_by_ref(req: ElementAction):
    """Observation-bound ref: re-walk its window and match the
    recorded identity exactly once. Any drift = STALE_ELEMENT,
    never old coordinates, never auto-refresh."""
    from . import state as state_mod
    rec = state_mod.lookup_ref(req.element_ref or "")
    if rec is None:
        raise state_mod.stale_element(req.element_ref or "",
                                      "unknown or expired ref")
    if rec.get("epoch") is not None and req.expected_epoch is not None \
            and rec["epoch"] != req.expected_epoch:
        raise state_mod.stale_element(req.element_ref or "",
                                      "epoch changed since observe")
    win = rec.get("window") or {}
    hwnd = win.get("hwnd")
    if not hwnd:
        raise state_mod.stale_element(req.element_ref or "",
                                      "no window bound to ref")
    try:
        window = _resolve_window(hwnd, None, None)
    except HTTPException:
        raise state_mod.stale_element(req.element_ref or "",
                                      "window gone")
    if win.get("pid") and window.get("pid") != win["pid"]:
        raise state_mod.stale_element(req.element_ref or "",
                                      "window recycled to another process")
    auto = _load_uia()
    root = _root_control(auto, window)
    pairs, _ = walk_elements(root, MAX_DEPTH_LIMIT, MAX_ELEMENTS_LIMIT,
                             include_value=False)
    found = [(info, ctl) for info, ctl in pairs
             if info["name"] == rec["name"]
             and info["automation_id"] == rec["automation_id"]
             and info["control_type"] == rec["control_type"]]
    if len(found) != 1:
        raise state_mod.stale_element(
            req.element_ref or "",
            f"identity now matches {len(found)} elements")
    info = element_info(found[0][1], found[0][0]["depth"],
                        include_value=True)
    info["element_ref"] = req.element_ref
    return window, info, found[0][1]


def _try_patterns(control, names: tuple[str, ...]) -> str | None:
    """Try UIA patterns in order; return the method that worked."""
    for getter, method in (
        ("GetInvokePattern", "Invoke"),
        ("GetSelectionItemPattern", "Select"),
        ("GetTogglePattern", "Toggle"),
        ("GetLegacyIAccessiblePattern", "DoDefaultAction"),
    ):
        if getter not in names:
            continue
        try:
            pattern = getattr(control, getter)()
            if pattern is not None:
                getattr(pattern, method)()
                return method.lower()
        except Exception:
            continue
    return None


@router.post("/gui/element/click",
             dependencies=[Depends(require_auth), Depends(gui_serial),
                           Depends(require_agent_control)])
def gui_element_click(req: ElementAction):
    activity.check_epoch(req.expected_epoch)
    window, info, control = _find_element(req)
    method = _try_patterns(control, (
        "GetInvokePattern", "GetSelectionItemPattern",
        "GetTogglePattern", "GetLegacyIAccessiblePattern"))
    if method is None:
        rect = info.get("rect") or {}
        if not rect.get("width") or not rect.get("height"):
            raise HTTPException(status_code=422, detail={
                "ok": False, "code": "NOT_INVOKABLE",
                "message": "element has no invokable pattern "
                           "and no clickable rectangle",
                "recovery": "observe again; use a parent/"
                            "sibling control or keyboard "
                            "navigation instead"})
        x = rect["x"] + rect["width"] // 2
        y = rect["y"] + rect["height"] // 2
        win_input.click(x, y)
        method = "coordinate"
        info = dict(info, clicked_at={"x": x, "y": y})
    logger.info("gui element click hwnd=%d name=%r type=%s method=%s",
                window["hwnd"], info["name"][:60],
                info["control_type"], method)
    from .gui import fresh_state
    from .verify import verify as run_verify
    if req.verify:
        evidence = run_verify(req.verify, req.verify_timeout,
                              before=info.get("value"))
    elif info.get("control_type") in ("CheckBox", "RadioButton"):
        # Default template: toggle property must change.
        try:
            after = element_info(control, info["depth"],
                                 include_value=True)
            changed = after.get("value") != info.get("value")
            evidence = {
                "effect_status": "confirmed" if changed
                else "not_confirmed",
                "condition": {"kind": "element_toggle_changed"},
                "before": info.get("value"),
                "after": after.get("value"), "source": "uia",
                "freshness": "just_observed"}
        except Exception as exc:
            evidence = {"effect_status": "unknown",
                        "observed": str(exc)[:200], "source": "uia"}
    else:
        evidence = {"effect_status": "not_requested"}
    from . import state as state_mod
    after_ev = state_mod.wait_predicate(req.after, req.wait_ms) \
        if req.after else None
    effect = (after_ev or {}).get("effect") or \
        evidence.get("effect_status", "not_requested")
    env = state_mod.envelope(window=window, elements=[info],
                             status="acted")
    return {"window": window, "element": info, "method": method,
            "evidence": evidence, "executed": True,
            "effect": effect, "after": after_ev,
            "state_envelope": env, "state": fresh_state()}


@router.post("/gui/element/focus",
             dependencies=[Depends(require_auth), Depends(gui_serial),
                           Depends(require_agent_control)])
def gui_element_focus(req: ElementAction):
    activity.check_epoch(req.expected_epoch)
    window, info, control = _find_element(req)
    try:
        control.SetFocus()
    except Exception as exc:
        raise HTTPException(status_code=422, detail={
            "ok": False, "code": "FOCUS_REFUSED",
            "message": f"element refused keyboard focus: {exc}",
            "recovery": "observe again; click the element or "
                        "use Tab navigation instead"}) from exc
    logger.info("gui element focus hwnd=%d name=%r type=%s",
                window["hwnd"], info["name"][:60], info["control_type"])
    from . import state as state_mod
    from .gui import fresh_state
    after_ev = state_mod.wait_predicate(req.after, req.wait_ms) \
        if req.after else None
    env = state_mod.envelope(window=window, elements=[info],
                             status="acted")
    return {"window": window, "element": info, "focused": True,
            "executed": True,
            "effect": (after_ev or {}).get("effect", "not_requested"),
            "after": after_ev, "state_envelope": env,
            "state": fresh_state()}


def foreground_elements(max_depth: int = 6,
                        max_elements: int = 300,
                        include_value: bool = False,
                        snapshot_id: str | None = None,
                        epoch=None, agent_id: str | None = None) -> dict:
    """Lean UIA tree of the foreground window for /snapshot
    include=elements and the element_exists wait condition.
    Never raises: snapshot must stay one reliable round trip, so
    failures come back as {available: False, error: ...}."""
    try:
        auto = _load_uia()
        import ctypes as _ctypes
        hwnd = int(_ctypes.windll.user32.GetForegroundWindow() or 0)
        if not hwnd:
            return {"available": False, "error": "no foreground window",
                    "elements": [], "count": 0, "truncated": False}
        window = window_info(hwnd)
        root = _root_control(auto, window)
        pairs, truncated = walk_elements(
            root, max(0, min(MAX_DEPTH_LIMIT, int(max_depth))),
            max(1, min(MAX_ELEMENTS_LIMIT, int(max_elements))),
            include_value=include_value)
        elements = [{
            "name": info["name"],
            "control_type": info["control_type"],
            "automation_id": info["automation_id"],
            "rect": info["rect"],
            "enabled": info["enabled"],
            "offscreen": info["offscreen"],
            "has_keyboard_focus": info["has_keyboard_focus"],
            "depth": info["depth"],
            **({"value": info.get("value")} if include_value else {}),
        } for info, _ in pairs]
        if snapshot_id:
            from . import state as state_mod
            elements = state_mod.register_elements(
                snapshot_id, window, elements, epoch=epoch,
                agent_id=agent_id)
        return {"available": True, "window": window,
                "elements": elements, "count": len(elements),
                "truncated": truncated}
    except HTTPException as exc:
        return {"available": False, "error": str(exc.detail),
                "elements": [], "count": 0, "truncated": False}
    except Exception as exc:
        return {"available": False, "error": str(exc),
                "elements": [], "count": 0, "truncated": False}

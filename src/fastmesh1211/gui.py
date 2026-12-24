"""GUI input, window management, clipboard and desktop-state routes.

Route handlers only; the mechanics live in win_input (native input),
windows (enumeration/activation) and clipboard modules. Windows-only
at call time; importing is safe on other platforms.
"""
from __future__ import annotations

import ctypes
import subprocess
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from . import clipboard, win_input
from .activity import (
    USER_TAKEOVER_INSTRUCTION,
    require_agent_control,
    user_takeover_error,
)
from .activity import manager as activity
from .core import logger
from .lifecycle import deduped_response, fencing_still_valid, gui_serial, run_idempotent
from .lifecycle import registry as gui_ops
from .screenshot import _monitors
from .security import redact_args, require_auth
from .windows import (
    activate_window,
    dpi_scale,
    enum_windows,
    input_desktop_name,
    window_info,
)

router = APIRouter()
AUTH = [Depends(require_auth)]
# GUI-mutating routes: auth first, then the user-takeover lock gate.
# Serial scheduler between auth and the takeover gate: one GUI
# mutation at a time (others queue, then 409 GUI_BUSY), and the
# takeover check runs after queueing so a request that waited while
# the user grabbed the mouse still gets its 423.
GATED = [Depends(require_auth), Depends(gui_serial),
         Depends(require_agent_control)]


def _takeover_http(**extra) -> HTTPException:
    exc = user_takeover_error()
    if extra:
        exc.detail = {**exc.detail, **extra}
    return exc


def _screen_size() -> tuple[int, int]:
    try:
        return win_input.screen_size()
    except Exception as exc:
        raise HTTPException(status_code=500,
                            detail=f"screen size unavailable: {exc}") from exc


def _check_xy(x: int, y: int) -> tuple[int, int]:
    w, h = _screen_size()
    if not (0 <= x < w and 0 <= y < h):
        raise HTTPException(
            status_code=400,
            detail=f"coordinates ({x},{y}) outside screen {w}x{h}")
    return w, h


def _check_button(button: str) -> str:
    button = button.lower()
    if button not in ("left", "right", "middle"):
        raise HTTPException(status_code=400,
                            detail=f"unknown button: {button}")
    return button


def _input(action) -> None:
    """Run a native-input callable, mapping failures to 500."""
    try:
        action()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500,
                            detail=f"input failed: {exc}") from exc


def fresh_state() -> dict:
    """Lightweight post-operation state attached to desktop-op
    responses, so the Agent does not need a follow-up round trip
    just to learn the control epoch / foreground window / cursor."""
    foreground = None
    try:
        hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if hwnd:
            info = window_info(hwnd)
            foreground = {"hwnd": info["hwnd"], "title": info["title"],
                          "process": info["process"]}
    except Exception:
        foreground = None
    cursor = None
    try:
        x, y = win_input.cursor_pos()
        cursor = {"x": x, "y": y}
    except Exception:
        cursor = None
    return {
        "control": {"state": activity.state_name,
                    "locked": activity.is_locked(),
                    "epoch": activity.epoch},
        "foreground_window": foreground,
        "cursor": cursor,
    }


def _with_state(payload: dict) -> dict:
    return {**payload, "state": fresh_state()}


def _acted(payload: dict, after=None, wait_ms: int = 0,
           evidence: dict | None = None) -> dict:
    """Act response: executed vs effect + same state envelope
    as observe, so no follow-up observe round trip is needed."""
    from . import state as state_mod
    after_ev = state_mod.wait_predicate(after, wait_ms) if after else None
    effect = (after_ev or {}).get("effect") or \
        (evidence or {}).get("effect_status", "not_requested")
    st = fresh_state()
    # control/cursor already ride in state; do not repeat them
    # in the envelope (token dedup).
    env = state_mod.envelope(
        window=st.get("foreground_window"), elements=[],
        status="acted")
    return {**payload, "executed": True, "effect": effect,
            "after": after_ev, "state_envelope": env, "state": st}



def _delta_envelope(since: str, agent_id) -> dict:
    """Post-act element delta vs the caller's observe baseline,
    so the model does not need a follow-up observe round trip.
    Walk failure degrades to an empty envelope marked
    diff_mode="unavailable" — the action already executed and
    must not fail because observation did."""
    from . import state as state_mod
    snap_id = state_mod.new_snapshot_id()
    try:
        from .uia import foreground_elements
        payload = foreground_elements(
            max_depth=6, max_elements=300, snapshot_id=snap_id,
            epoch=activity.epoch, agent_id=agent_id)
        if not payload.get("available"):
            raise RuntimeError(payload.get("error")
                               or "elements unavailable")
        full = payload.get("elements", [])
        window = payload.get("window")
        trunc = bool(payload.get("truncated"))
        mode, env_elements, removed = state_mod.diff_elements(
            since, window, full, agent_id=agent_id,
            truncated=trunc, depth=6, max_elements=300)
        state_mod.remember_snapshot(
            snap_id, window, full, agent_id=agent_id,
            truncated=trunc, depth=6, max_elements=300)
        env = state_mod.envelope(
            snapshot_id=snap_id,
            window=state_mod.slim_window(window),
            elements=state_mod.slim_elements(env_elements),
            base_snapshot_id=since if mode == "delta" else None,
            truncated=trunc, status="acted",
            extra_diff={
                "diff_mode": mode,
                "reset": mode == "full",
                "removed_keys": removed,
                "elements_total": len(full)})
        state_mod.record_observe(
            agent_id, mode, returned=len(env_elements),
            total=len(full),
            payload_bytes=len(str(env["elements"]).encode()),
            reset=mode == "full")
        return env
    except Exception as exc:
        return state_mod.envelope(
            snapshot_id=snap_id, window=None, elements=[],
            status="acted",
            extra_diff={
                "diff_mode": "unavailable", "reset": True,
                "removed_keys": [], "elements_total": 0,
                "observe_error": str(exc)[:200],
                "recovery": "action executed; observe again "
                            "for current elements"})


def _attach_delta(out: dict, since, agent_id) -> dict:
    if not since or not isinstance(out, dict):
        return out
    env = _delta_envelope(since, agent_id)
    out = {**out, "state_envelope": env}
    if env.get("diff_mode") in ("full", "delta"):
        out["snapshot_id"] = env["snapshot_id"]
    return out

class GuiMove(BaseModel):
    x: int
    y: int
    expected_epoch: int | None = None


class GuiClick(BaseModel):
    x: int
    y: int
    button: str = "left"
    clicks: int = 1
    expected_epoch: int | None = None
    request_id: str | None = None
    verify: dict | None = None
    verify_timeout: float = 5.0
    after: dict | None = None
    wait_ms: int = 0


class GuiType(BaseModel):
    text: str
    expected_epoch: int | None = None
    request_id: str | None = None
    verify: dict | None = None
    verify_timeout: float = 5.0
    after: dict | None = None
    wait_ms: int = 0


class GuiKey(BaseModel):
    keys: list[str] | None = None
    key: str | None = None
    expected_epoch: int | None = None
    after: dict | None = None
    wait_ms: int = 0


class GuiFocus(BaseModel):
    hwnd: int | None = None
    title_contains: str | None = None
    process: str | None = None
    # HWND-reuse guard: when acting on a remembered hwnd, pass the
    # pid/process seen with it; a recycled hwnd now owned by another
    # process is a 409 instead of focusing the wrong window.
    expected_pid: int | None = None
    expected_process: str | None = None
    expected_epoch: int | None = None


class GuiScroll(BaseModel):
    x: int
    y: int
    amount: int
    horizontal: bool = False
    expected_epoch: int | None = None


class GuiDrag(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int
    duration: float = 0.5
    button: str = "left"
    expected_epoch: int | None = None


class GuiClipboard(BaseModel):
    text: str
    expected_epoch: int | None = None


class GuiLaunch(BaseModel):
    program: str
    args: list[str] = Field(default_factory=list)
    wait_title_contains: str | None = None
    timeout: float = 15
    expected_epoch: int | None = None
    # Idempotency: same id+payload returns the original launch
    # record instead of starting a second copy.
    request_id: str | None = None
    verify: dict | None = None
    verify_timeout: float = 5.0


@router.get("/gui/screen", dependencies=AUTH)
def gui_screen():
    w, h = _screen_size()
    return {"width": w, "height": h, "dpi_scale": dpi_scale(),
            "monitors": _monitors()}


@router.post("/gui/move", dependencies=GATED)
def gui_move(req: GuiMove):
    activity.check_epoch(req.expected_epoch)
    w, h = _check_xy(req.x, req.y)
    _input(lambda: win_input.move_to(req.x, req.y))
    pos = win_input.cursor_pos()
    logger.info("gui move x=%d y=%d -> %s", req.x, req.y, pos)
    return _with_state({"x": pos[0], "y": pos[1], "width": w, "height": h})


@router.post("/gui/click", dependencies=GATED)
def gui_click(req: GuiClick):
    return run_idempotent(
        "click", req.request_id,
        {"x": req.x, "y": req.y, "button": req.button,
         "clicks": req.clicks, "verify": req.verify},
        lambda: _gui_click(req))


def _gui_click(req: GuiClick):
    activity.check_epoch(req.expected_epoch)
    button = _check_button(req.button)
    if req.clicks not in (1, 2):
        raise HTTPException(status_code=400, detail="clicks must be 1 or 2")
    w, h = _check_xy(req.x, req.y)
    _input(lambda: win_input.click(req.x, req.y, button, req.clicks))
    pos = win_input.cursor_pos()
    logger.info("gui click x=%d y=%d button=%s clicks=%d",
                req.x, req.y, button, req.clicks)
    from .verify import verify as run_verify
    evidence = run_verify(req.verify, req.verify_timeout) \
        if req.verify else {"effect_status": "not_requested"}
    return _acted({"x": pos[0], "y": pos[1], "button": button,
                   "clicks": req.clicks, "width": w, "height": h,
                   "evidence": evidence},
                  req.after, req.wait_ms, evidence)


@router.post("/gui/type", dependencies=GATED)
def gui_type(req: GuiType):
    import hashlib
    return run_idempotent(
        "type", req.request_id,
        {"text_sha256": hashlib.sha256(
            req.text.encode("utf-8")).hexdigest(),
         "verify": req.verify},
        lambda: _gui_type(req))


def _gui_type(req: GuiType):
    activity.check_epoch(req.expected_epoch)
    if not req.text:
        raise HTTPException(status_code=400, detail="text must not be empty")
    method = "sendinput"
    try:
        typed = win_input.type_unicode_abortable(
            req.text, should_abort=activity.is_locked)
    except InterruptedError as exc:
        win_input.release_modifiers()
        logger.info("gui type aborted by user takeover chars_typed=%d",
                    getattr(exc, "chars_typed", 0))
        raise _takeover_http(
            chars_typed=getattr(exc, "chars_typed", 0)) from None
    if typed < 0:
        if activity.is_locked():
            raise _takeover_http(chars_typed=0)
        _input(lambda: clipboard.type_via_clipboard(req.text))
        method = "clipboard"
    elif typed < len(req.text):
        # Partial SendInput failure after some characters: do not
        # retype the whole text via clipboard (would duplicate).
        raise HTTPException(
            status_code=500,
            detail=f"typing stopped after {typed}/{len(req.text)} chars")
    logger.info("gui type chars=%d method=%s", len(req.text), method)
    from .verify import verify as run_verify
    if req.verify:
        evidence = run_verify(req.verify, req.verify_timeout)
    else:
        # Default template: typed text present in a control value.
        evidence = run_verify(
            {"kind": "element_value_contains", "text": req.text},
            timeout=0.8)
    return _acted({"chars": len(req.text), "method": method,
                   "evidence": evidence},
                  req.after, req.wait_ms, evidence)


@router.post("/gui/key", dependencies=GATED)
def gui_key(req: GuiKey):
    activity.check_epoch(req.expected_epoch)
    if req.keys:
        keys = [win_input.normalize_key(k) for k in req.keys]
    elif req.key:
        keys = [win_input.normalize_key(req.key)]
    else:
        raise HTTPException(status_code=400, detail="provide keys or key")
    for k in keys:
        if win_input.key_vk(k) is None:
            raise HTTPException(status_code=400, detail=f"unknown key: {k}")
    _input(lambda: win_input.press_keys(keys))
    logger.info("gui key keys=%s", keys)
    return _acted({"keys": keys}, req.after, req.wait_ms)


@router.get("/gui/windows", dependencies=AUTH)
def gui_windows():
    titles = enum_windows(include_hidden=False)
    logger.info("gui windows count=%d", len(titles))
    return {"windows": titles, "count": len(titles)}


@router.post("/gui/focus", dependencies=GATED)
def gui_focus(req: GuiFocus):
    activity.check_epoch(req.expected_epoch)
    if req.hwnd is None and not req.title_contains and not req.process:
        raise HTTPException(
            status_code=400,
            detail="provide hwnd, title_contains or process")
    candidates = enum_windows(include_hidden=True)
    match = None
    if req.hwnd is not None:
        match = next((w for w in candidates if w["hwnd"] == req.hwnd), None)
        if match is None and ctypes.windll.user32.IsWindow(req.hwnd):
            match = window_info(req.hwnd)
    else:
        pool = candidates
        if req.title_contains:
            needle = req.title_contains.lower()
            pool = [w for w in pool if needle in w["title"].lower()]
        if req.process:
            proc = req.process.lower()
            exact = [w for w in pool if w["process"].lower() == proc]
            pool = exact or [w for w in pool if proc in w["process"].lower()]
        pool.sort(key=lambda w: (not w["visible"], w["minimized"]))
        match = pool[0] if pool else None
    if match is None:
        raise HTTPException(status_code=404, detail="window not found")
    if req.hwnd is not None and (
            (req.expected_pid is not None
             and match["pid"] != req.expected_pid)
            or (req.expected_process
                and match["process"].lower()
                != req.expected_process.lower())):
        raise HTTPException(status_code=409, detail={
            "ok": False, "code": "HWND_REUSED",
            "message": "hwnd now belongs to a different process",
            "instruction": "窗口句柄已被回收复用，重新 snapshot/windows "
                           "确认目标窗口后再操作。",
            "window": match})
    achieved = activate_window(match["hwnd"])
    info = window_info(match["hwnd"])
    logger.info("gui focus hwnd=%d title=%r process=%s foreground=%s",
                info["hwnd"], info["title"][:80], info["process"], achieved)
    return _with_state({"window": info, "foreground": achieved})


@router.post("/gui/scroll", dependencies=GATED)
def gui_scroll(req: GuiScroll):
    activity.check_epoch(req.expected_epoch)
    if req.amount == 0 or abs(req.amount) > 10000:
        raise HTTPException(
            status_code=400,
            detail="amount must be non-zero, |amount| <= 10000")
    w, h = _check_xy(req.x, req.y)

    def do_scroll():
        win_input.move_to(req.x, req.y)
        win_input.scroll(req.amount, req.horizontal)

    _input(do_scroll)
    logger.info("gui scroll x=%d y=%d amount=%d horizontal=%s",
                req.x, req.y, req.amount, req.horizontal)
    return _with_state({"x": req.x, "y": req.y, "amount": req.amount,
                        "horizontal": req.horizontal,
                        "width": w, "height": h})


@router.post("/gui/drag", dependencies=GATED)
def gui_drag(req: GuiDrag):
    activity.check_epoch(req.expected_epoch)
    button = _check_button(req.button)
    if not (0 <= req.duration <= 10):
        raise HTTPException(status_code=400,
                            detail="duration must be 0..10 seconds")
    _check_xy(req.x1, req.y1)
    w, h = _check_xy(req.x2, req.y2)
    try:
        win_input.drag_to(req.x1, req.y1, req.x2, req.y2,
                          req.duration, button,
                          should_abort=activity.is_locked)
    except InterruptedError:
        logger.info("gui drag aborted by user takeover")
        raise _takeover_http() from None
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500,
                            detail=f"input failed: {exc}") from exc
    pos = win_input.cursor_pos()
    logger.info("gui drag (%d,%d)->(%d,%d) button=%s duration=%.2f",
                req.x1, req.y1, req.x2, req.y2, button, req.duration)
    return _with_state({"x1": req.x1, "y1": req.y1, "x2": req.x2,
                        "y2": req.y2, "button": button,
                        "duration": req.duration, "x": pos[0],
                        "y": pos[1], "width": w, "height": h})


@router.get("/gui/clipboard", dependencies=AUTH)
def gui_clipboard_get():
    text = clipboard.get_text()
    formats = clipboard.format_count()
    logger.info("gui clipboard get has_text=%s chars=%d formats=%d",
                text is not None, len(text or ""), formats)
    return {"text": text, "has_text": text is not None,
            "chars": len(text or ""), "formats": formats}


@router.post("/gui/clipboard", dependencies=GATED)
def gui_clipboard_set(req: GuiClipboard):
    activity.check_epoch(req.expected_epoch)
    accepted = clipboard.set_text(req.text)
    time.sleep(0.1)
    back = clipboard.get_text()
    ok = accepted and ((back == req.text)
                       or (req.text == "" and back in ("", None)))
    logger.info("gui clipboard set chars=%d ok=%s", len(req.text), ok)
    if not ok:
        raise HTTPException(
            status_code=500,
            detail="clipboard set could not be verified")
    return _with_state({"chars": len(req.text), "ok": True})


@router.post("/gui/launch", dependencies=GATED)
def gui_launch(req: GuiLaunch):
    activity.check_epoch(req.expected_epoch)
    record, created = gui_ops.begin("launch", req.request_id, {
        "program": req.program, "args": req.args,
        "wait_title_contains": req.wait_title_contains})
    if not created:
        return deduped_response(record)
    try:
        result = _gui_launch(req)
    except HTTPException as exc:
        gui_ops.finish(req.request_id, "failed", error=str(exc.detail))
        raise
    gui_ops.finish(req.request_id, "done", result={
        k: result.get(k) for k in ("pid", "found", "window", "waited_ms")})
    if req.request_id:
        result = {**result, "request_id": req.request_id,
                  "deduplicated": False, "status": "done"}
    return result


def _gui_launch(req: GuiLaunch):
    if not req.program.strip():
        raise HTTPException(status_code=400,
                            detail="program must not be empty")
    timeout = max(1.0, min(60.0, float(req.timeout)))
    creationflags = 0
    for name in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP",
                 "CREATE_BREAKAWAY_FROM_JOB"):
        creationflags |= getattr(subprocess, name, 0)
    try:
        proc = subprocess.Popen(
            [req.program, *req.args],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=creationflags)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail=f"program not found: {req.program}") from None
    except Exception as exc:
        raise HTTPException(status_code=500,
                            detail=f"launch failed: {exc}") from exc
    needle = (req.wait_title_contains or "").lower()
    proc_name = Path(req.program).name.lower()
    t0 = time.time()
    found = None
    while time.time() - t0 < timeout:
        for win in enum_windows(include_hidden=True):
            if needle:
                if needle in win["title"].lower():
                    found = win
                    break
            elif win["pid"] == proc.pid or win["process"].lower() == proc_name:
                if win["visible"]:
                    found = win
                    break
        if found is not None:
            break
        time.sleep(0.5)
    waited_ms = int((time.time() - t0) * 1000)
    logger.info("gui launch program=%s args=%s pid=%d found=%s waited_ms=%d",
                Path(req.program).name, redact_args(req.args), proc.pid,
                found is not None, waited_ms)
    from .verify import verify as run_verify
    if req.verify:
        evidence = run_verify(req.verify, req.verify_timeout)
    else:
        # Default template: launch waits for its window already.
        evidence = {
            "effect_status": "confirmed" if found else "not_confirmed",
            "condition": {"kind": "window_exists",
                          "title_contains": req.wait_title_contains,
                          "process": proc_name},
            "observed": found, "source": "window",
            "freshness": "just_observed"}
    return _with_state({"pid": proc.pid, "found": found is not None,
                        "window": found, "waited_ms": waited_ms,
                        "evidence": evidence})


class GuiWindowAction(BaseModel):
    hwnd: int
    action: str  # focus|minimize|maximize|restore|close
    expected_pid: int | None = None
    expected_process: str | None = None
    expected_epoch: int | None = None
    verify: dict | None = None
    verify_timeout: float = 5.0


def _window_action(req: GuiWindowAction, close: bool = False):
    activity.check_epoch(req.expected_epoch)
    action = "close" if close else req.action.lower()
    if action not in ("focus", "minimize", "maximize", "restore",
                      "close"):
        raise HTTPException(400, f"unknown window action: {action}")
    info = window_info(req.hwnd)
    if (req.expected_pid is not None
            and info["pid"] != req.expected_pid) or \
            (req.expected_process
             and info["process"].lower()
             != req.expected_process.lower()):
        raise HTTPException(409, detail={
            "ok": False, "code": "HWND_REUSED",
            "message": "hwnd now belongs to a different process",
            "window": info})
    from .windows import window_command
    ok = window_command(req.hwnd, action)
    from .verify import verify as run_verify
    if req.verify:
        evidence = run_verify(req.verify, req.verify_timeout,
                              before=info)
    elif action == "close":
        evidence = run_verify(
            {"kind": "window_gone", "hwnd": req.hwnd}, timeout=3.0,
            before=info)
    else:
        evidence = {"effect_status": "not_requested"}
    return _with_state({"ok": ok, "action": action,
                        "window": window_info(req.hwnd)
                        if action != "close" else info,
                        "evidence": evidence})


@router.post("/gui/window-action", dependencies=GATED)
def gui_window_action(req: GuiWindowAction):
    """Focus/minimize/maximize/restore a window (not close)."""
    return _window_action(req)


@router.post("/gui/window-close", dependencies=GATED)
def gui_window_close(req: GuiWindowAction):
    """Ask a window to close (WM_CLOSE; not a process kill)."""
    return _window_action(req, close=True)


def desktop_state() -> dict:
    """Input-desktop state (normal/locked/secure desktop).

    Was GET /gui/state until 0.10.28; folded into /snapshot as
    ``desktop_state`` — one state view, not three overlapping ones.
    """
    if not hasattr(ctypes, "windll"):
        return {"state": "unknown", "detail": "not Windows",
                "desktop_name": None, "foreground_window": None,
                "screen": None}
    user32 = ctypes.windll.user32
    desktop_name, err = input_desktop_name()
    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    foreground = window_info(fg_hwnd) if fg_hwnd else None
    fg_process = (foreground or {}).get("process", "").lower()
    if desktop_name is None:
        state = "secure_desktop_or_unavailable"
        detail = f"OpenInputDesktop failed (error {err})"
    elif desktop_name == "Default":
        state, detail = "normal", "input desktop is Default"
    elif desktop_name == "Winlogon":
        if fg_process == "consent.exe":
            state = "secure_desktop_or_unavailable"
            detail = "UAC consent prompt on secure desktop"
        elif fg_process == "logonui.exe":
            state, detail = "locked", "logon UI on Winlogon desktop"
        else:
            state = "secure_desktop_or_unavailable"
            detail = ("Winlogon desktop active "
                      "(locked or UAC; cannot distinguish)")
    else:
        state = "unknown"
        detail = f"unexpected input desktop: {desktop_name}"
    try:
        w, h = _screen_size()
        screen = {"width": w, "height": h, "dpi_scale": dpi_scale()}
    except Exception:
        screen = None
    logger.info("gui state state=%s desktop=%s foreground_process=%s",
                state, desktop_name, fg_process)
    return {"state": state, "detail": detail,
            "desktop_name": desktop_name,
            "foreground_window": foreground, "screen": screen}


class RequestResumeBody(BaseModel):
    reason: str = Field(default="", max_length=500)


@router.post("/gui/request-resume", dependencies=AUTH)
def gui_request_resume(body: RequestResumeBody | None = None):
    """Ask the user to let the Agent continue while paused.

    Pops a normal (capture-visible) dialog on the PC with
    允许继续 / 暂不允许 — for users on remote desktop who cannot
    see the capture-excluded bubble.  One pending request at a
    time; deny/dismiss start a cooldown.  Then wait with
    /gui/wait-resume for the outcome."""
    result = activity.agent_request_resume(
        body.reason if body else "")
    logger.info("gui request-resume status=%s", result["status"])
    return result


@router.get("/gui/control-state", dependencies=AUTH)
def gui_control_state():
    """Who owns the desktop right now: normal / user_takeover /
    resuming, plus the GUI lease holder.  Read-only."""
    from .agents import gui_lease
    return {**activity.control_state(),
            "gui_lease": gui_lease.current()}


@router.get("/gui/wait-resume", dependencies=AUTH)
def gui_wait_resume(timeout: float = Query(default=30.0)):
    """Long-poll (timeout capped at 60s) until the user clicks the
    bubble / tray item to let the Agent continue.  Returns
    ``resumed: true`` plus the re-screenshot instruction, or
    ``resumed: false`` if still locked at timeout — call again to
    keep waiting, never retry GUI input meanwhile."""
    result = activity.wait_resume(timeout)
    logger.info("gui wait-resume state=%s resumed=%s",
                result["state"], result["resumed"])
    return result


# ------------------------------------------------------------ sequence

class GuiSequence(BaseModel):
    ops: list[dict]
    expected_epoch: int | None = None
    # Idempotency: same id+payload returns the original outcome
    # (done/interrupted/unknown) instead of re-running the ops.
    request_id: str | None = None


_SEQUENCE_OPS = ("move", "click", "drag", "scroll", "key", "type", "wait")
_SEQUENCE_MAX_OPS = 100
_SEQUENCE_MAX_WAIT = 60.0


def _seq_bad(index: int, msg: str):
    raise HTTPException(status_code=400,
                        detail=f"invalid op at index {index}: {msg}")


def _seq_xy(index: int, raw: dict, op: dict, w: int, h: int,
            xkey: str = "x", ykey: str = "y") -> None:
    x, y = raw.get(xkey), raw.get(ykey)
    if not isinstance(x, int) or not isinstance(y, int) \
            or isinstance(x, bool) or isinstance(y, bool):
        _seq_bad(index, f"{xkey}/{ykey} must be integers")
    if not (0 <= x < w and 0 <= y < h):
        _seq_bad(index, f"coordinates ({x},{y}) outside screen {w}x{h}")
    op[xkey], op[ykey] = x, y


def _seq_button(index: int, raw: dict, op: dict) -> None:
    button = str(raw.get("button", "left")).lower()
    if button not in ("left", "right", "middle"):
        _seq_bad(index, f"unknown button: {button}")
    op["button"] = button


def _validate_sequence(ops: list[dict]) -> list[dict]:
    """Validate every op upfront: an invalid op anywhere means
    nothing executes (no half-done sequences from a typo)."""
    if not ops:
        raise HTTPException(status_code=400,
                            detail="ops must not be empty")
    if len(ops) > _SEQUENCE_MAX_OPS:
        raise HTTPException(
            status_code=400,
            detail=f"ops limited to {_SEQUENCE_MAX_OPS} per sequence")
    w, h = _screen_size()
    total_wait = 0.0
    total_chars = 0
    validated = []
    for i, raw in enumerate(ops):
        if not isinstance(raw, dict):
            _seq_bad(i, "op must be an object")
        kind = raw.get("op")
        if kind not in _SEQUENCE_OPS:
            _seq_bad(i, f"unknown op: {kind!r} (want one of {_SEQUENCE_OPS})")
        op = {"op": kind}
        if kind == "move":
            _seq_xy(i, raw, op, w, h)
        elif kind == "click":
            _seq_xy(i, raw, op, w, h)
            _seq_button(i, raw, op)
            clicks = raw.get("clicks", 1)
            if clicks not in (1, 2):
                _seq_bad(i, "clicks must be 1 or 2")
            op["clicks"] = clicks
        elif kind == "drag":
            _seq_xy(i, raw, op, w, h, "x1", "y1")
            _seq_xy(i, raw, op, w, h, "x2", "y2")
            _seq_button(i, raw, op)
            duration = raw.get("duration", 0.5)
            if not isinstance(duration, (int, float)) \
                    or not (0 <= duration <= 10):
                _seq_bad(i, "duration must be 0..10 seconds")
            op["duration"] = float(duration)
        elif kind == "scroll":
            _seq_xy(i, raw, op, w, h)
            amount = raw.get("amount")
            if not isinstance(amount, int) or amount == 0 \
                    or abs(amount) > 10000:
                _seq_bad(i, "amount must be a non-zero int, |amount| <= 10000")
            op["amount"] = amount
            op["horizontal"] = bool(raw.get("horizontal", False))
        elif kind == "key":
            keys = raw.get("keys")
            if not keys and raw.get("key"):
                keys = [raw["key"]]
            if not keys or not all(isinstance(k, str) for k in keys):
                _seq_bad(i, "provide keys (list) or key (string)")
            normalized = [win_input.normalize_key(k) for k in keys]
            for k in normalized:
                if win_input.key_vk(k) is None:
                    _seq_bad(i, f"unknown key: {k}")
            op["keys"] = normalized
        elif kind == "type":
            text = raw.get("text")
            if not isinstance(text, str) or not text:
                _seq_bad(i, "text must be a non-empty string")
            total_chars += len(text)
            if total_chars > 10000:
                _seq_bad(i, "total type text limited to 10000 chars")
            op["text"] = text
        elif kind == "wait":
            seconds = raw.get("seconds")
            if not isinstance(seconds, (int, float)) \
                    or not (0 <= seconds <= 30):
                _seq_bad(i, "seconds must be 0..30")
            total_wait += float(seconds)
            if total_wait > _SEQUENCE_MAX_WAIT:
                _seq_bad(i, f"total wait limited to {_SEQUENCE_MAX_WAIT:.0f}s")
            op["seconds"] = float(seconds)
        validated.append(op)
    return validated


def _run_sequence_op(op: dict) -> dict:
    kind = op["op"]
    if kind == "move":
        _input(lambda: win_input.move_to(op["x"], op["y"]))
        return {"x": op["x"], "y": op["y"]}
    if kind == "click":
        _input(lambda: win_input.click(op["x"], op["y"], op["button"],
                                       op["clicks"]))
        return {"x": op["x"], "y": op["y"], "button": op["button"],
                "clicks": op["clicks"]}
    if kind == "drag":
        win_input.drag_to(op["x1"], op["y1"], op["x2"], op["y2"],
                          op["duration"], op["button"],
                          should_abort=activity.is_locked)
        return {"x": op["x2"], "y": op["y2"]}
    if kind == "scroll":
        def do_scroll():
            win_input.move_to(op["x"], op["y"])
            win_input.scroll(op["amount"], op["horizontal"])
        _input(do_scroll)
        return {"x": op["x"], "y": op["y"], "amount": op["amount"]}
    if kind == "key":
        _input(lambda: win_input.press_keys(op["keys"]))
        return {"keys": op["keys"]}
    if kind == "type":
        typed = win_input.type_unicode_abortable(
            op["text"], should_abort=activity.is_locked)
        if typed < 0:
            if activity.is_locked():
                raise InterruptedError("user takeover")
            _input(lambda: clipboard.type_via_clipboard(op["text"]))
            return {"chars": len(op["text"]), "method": "clipboard"}
        if typed < len(op["text"]):
            raise HTTPException(
                status_code=500,
                detail=f"typing stopped after {typed}/{len(op['text'])} chars")
        return {"chars": len(op["text"]), "method": "sendinput"}
    if kind == "wait":
        deadline = time.monotonic() + op["seconds"]
        while True:
            if activity.is_locked():
                raise InterruptedError("user takeover")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.05, remaining))
        return {"seconds": op["seconds"]}
    raise AssertionError(kind)  # validated upstream


@router.post("/gui/sequence", dependencies=GATED)
def gui_sequence(req: GuiSequence):
    """Execute an ordered batch of input ops in ONE request.

    All ops are validated before anything runs.  Ops then execute
    locally in order with per-op results; a user takeover aborts the
    remaining ops immediately and the response reports where it
    stopped (ok=false, code=USER_TAKEOVER, stopped_at, results so
    far) instead of silently continuing.  One bubble indication
    covers the whole sequence."""
    activity.check_epoch(req.expected_epoch)
    ops = _validate_sequence(req.ops)
    record, created = gui_ops.begin(
        "sequence", req.request_id, {"ops": ops})
    if not created:
        return deduped_response(record)
    try:
        return _run_sequence(req, ops)
    finally:
        # A chord interrupted mid-press must not leave modifiers
        # logically down for the user or the next operation.
        win_input.release_modifiers()


def _run_sequence(req: GuiSequence, ops: list[dict]) -> dict:
    results = []
    for i, op in enumerate(ops):
        if not fencing_still_valid():
            # Lease lost mid-sequence (force-release/expiry):
            # remaining input must not land under a new holder.
            out = {
                "ok": False, "code": "GUI_BUSY",
                "conflict_kind": "lease_lost", "do_not_retry": True,
                "instruction": "GUI 租约已易主，剩余操作已停止。"
                    "不要重试：GET /snapshot 重新观察后再决定。",
                "completed": len(results), "stopped_at": i,
                "results": results, "state": fresh_state(),
            }
            gui_ops.finish(req.request_id, "interrupted", result={
                k: out[k] for k in ("completed", "stopped_at",
                                    "results")})
            return out
        if activity.is_locked():
            logger.info("gui sequence aborted by takeover at op %d/%d",
                        i, len(ops))
            out = {
                "ok": False, "code": "USER_TAKEOVER",
                "instruction": USER_TAKEOVER_INSTRUCTION,
                "completed": len(results), "stopped_at": i,
                "results": results, "state": fresh_state(),
            }
            gui_ops.finish(req.request_id, "interrupted", result={
                k: out[k] for k in ("completed", "stopped_at", "results")})
            return out
        try:
            detail = _run_sequence_op(op)
        except InterruptedError:
            logger.info("gui sequence interrupted by takeover at op %d/%d",
                        i, len(ops))
            out = {
                "ok": False, "code": "USER_TAKEOVER",
                "instruction": USER_TAKEOVER_INSTRUCTION,
                "completed": len(results), "stopped_at": i,
                "results": results, "state": fresh_state(),
            }
            gui_ops.finish(req.request_id, "interrupted", result={
                k: out[k] for k in ("completed", "stopped_at", "results")})
            return out
        except HTTPException as exc:
            results.append({"index": i, "op": op["op"], "ok": False,
                            "error": str(exc.detail)})
            out = {"ok": False, "code": "OP_FAILED",
                   "completed": len(results) - 1, "stopped_at": i,
                   "results": results, "state": fresh_state()}
            gui_ops.finish(req.request_id, "failed", result={
                k: out[k] for k in ("completed", "stopped_at", "results")},
                error=str(exc.detail))
            return out
        except Exception as exc:
            results.append({"index": i, "op": op["op"], "ok": False,
                            "error": f"input failed: {exc}"})
            out = {"ok": False, "code": "OP_FAILED",
                   "completed": len(results) - 1, "stopped_at": i,
                   "results": results, "state": fresh_state()}
            gui_ops.finish(req.request_id, "failed", result={
                k: out[k] for k in ("completed", "stopped_at", "results")},
                error=f"input failed: {exc}")
            return out
        results.append({"index": i, "op": op["op"], "ok": True, **detail})
    logger.info("gui sequence done ops=%d", len(ops))
    out = {"ok": True, "completed": len(results), "stopped_at": None,
           "results": results, "state": fresh_state()}
    gui_ops.finish(req.request_id, "done", result={
        k: out[k] for k in ("completed", "stopped_at", "results")})
    if req.request_id:
        out = {**out, "request_id": req.request_id,
               "deduplicated": False, "status": "done"}
    return out


class ActRequest(BaseModel):
    """Unified act (0.10.44): one verb, envelope back."""
    action: str
    x: int | None = None
    y: int | None = None
    button: str = "left"
    clicks: int = 1
    text: str | None = None
    keys: list[str] | None = None
    key: str | None = None
    element_ref: str | None = None
    name: str | None = None
    automation_id: str | None = None
    control_type: str | None = None
    expected_epoch: int | None = None
    request_id: str | None = None
    after: dict | None = None
    wait_ms: int = 0
    # Observe baseline: when set, the response envelope carries
    # the post-act element delta (no follow-up observe needed).
    since: str | None = None
    # Composite act_sequence step fields: action="wait" uses
    # condition + timeout (seconds, 0..30); action="verify" uses
    # after + wait_ms (0 = one check).
    condition: dict | None = None
    timeout: float | None = None


@router.post("/act", dependencies=GATED)
def act(req: ActRequest, request: Request = None):
    """click|type|key|element_click|element_focus in one call;
    returns executed/effect + state_envelope. With since=<observe
    baseline> the envelope carries the post-act element delta.
    Capability, fencing and Operation recording apply as on the
    underlying routes (protocol middleware + admission)."""
    from . import state as state_mod
    state_mod.validate_after(req.after)
    a = req.action.strip().lower()
    if a == "click":
        if req.x is None or req.y is None:
            raise HTTPException(status_code=400,
                                detail="act click needs x and y")
        out = gui_click(GuiClick(
            x=req.x, y=req.y, button=req.button, clicks=req.clicks,
            expected_epoch=req.expected_epoch,
            request_id=req.request_id, after=req.after,
            wait_ms=req.wait_ms))
    elif a == "type":
        if not req.text:
            raise HTTPException(status_code=400,
                                detail="act type needs text")
        out = gui_type(GuiType(
            text=req.text, expected_epoch=req.expected_epoch,
            request_id=req.request_id, after=req.after,
            wait_ms=req.wait_ms))
    elif a == "key":
        out = gui_key(GuiKey(keys=req.keys, key=req.key,
                             expected_epoch=req.expected_epoch,
                             after=req.after, wait_ms=req.wait_ms))
    elif a in ("element_click", "element_focus"):
        from .uia import ElementAction, gui_element_click, gui_element_focus
        ea = ElementAction(
            element_ref=req.element_ref, name=req.name,
            automation_id=req.automation_id,
            control_type=req.control_type,
            expected_epoch=req.expected_epoch, after=req.after,
            wait_ms=req.wait_ms)
        out = gui_element_click(ea) if a == "element_click" \
            else gui_element_focus(ea)
    else:
        raise HTTPException(
            status_code=400,
            detail="action must be click, type, key, element_click "
                   "or element_focus")
    if req.since:
        from .security import identity_from_request
        identity = identity_from_request(request) \
            if request is not None else None
        out = _attach_delta(
            out, req.since,
            identity.agent_id if identity else None)
    return out


class ActSequenceRequest(BaseModel):
    """Restricted sequence (0.10.45): homogeneous act steps only.
    No loop/else/arbitrary expressions. A step that depends on a
    UI change from the previous step (depends_on_ui=true) requires
    the previous step to carry an after whitelist predicate guard.
    Fail = stop, report completed/stopped_at/reason/state. The
    whole sequence is never replayed: request_id dedupes; unknown
    outcomes stay ordinary log rows."""
    steps: list[ActRequest]
    request_id: str | None = None
    depends_on_ui: list[bool] | None = None
    # Observe baseline: one delta envelope after the sequence
    # ends (per-step since is ignored — no per-step walks).
    since: str | None = None


_SEQ_MAX_STEPS = 20
_SEQ_MAX_WAIT_MS = 30_000
_SEQ_ACT_ACTIONS = ("click", "type", "key", "element_click",
                    "element_focus")
_SEQ_WAIT_ACTIONS = ("wait", "verify")
_SEQ_ACTIONS = _SEQ_ACT_ACTIONS + _SEQ_WAIT_ACTIONS
_WAIT_DEFAULT_TIMEOUT = 10.0


def _step_wait_ms(step: ActRequest) -> int:
    """Wait budget consumed by one step (ms)."""
    action = step.action.strip().lower()
    if action == "wait":
        timeout = (_WAIT_DEFAULT_TIMEOUT if step.timeout is None
                   else float(step.timeout))
        return int(max(0.0, timeout) * 1000)
    return max(0, step.wait_ms or 0)


def _validate_act_sequence(req: ActSequenceRequest) -> None:
    from . import state as state_mod
    if not req.steps or len(req.steps) > _SEQ_MAX_STEPS:
        raise HTTPException(status_code=400, detail={
            "code": "bad_sequence",
            "message": f"steps must be 1..{_SEQ_MAX_STEPS}",
            "retryable": False, "reobserve_required": False,
            "recovery": "split into shorter sequences and "
                        "re-observe between them"})
    total_wait = sum(_step_wait_ms(s) for s in req.steps)
    if total_wait > _SEQ_MAX_WAIT_MS:
        raise HTTPException(status_code=400, detail={
            "code": "bad_sequence",
            "message": f"total wait_ms {total_wait} exceeds "
                       f"{_SEQ_MAX_WAIT_MS}",
            "retryable": False, "reobserve_required": False,
            "recovery": "reduce wait_ms; observe again instead "
                        "of waiting longer in one sequence"})
    deps = req.depends_on_ui or [False] * len(req.steps)
    if len(deps) != len(req.steps):
        raise HTTPException(status_code=400, detail={
            "code": "bad_sequence",
            "message": "depends_on_ui must align with steps",
            "retryable": False, "reobserve_required": False,
            "recovery": "one boolean per step"})
    for i, step in enumerate(req.steps):
        action = step.action.strip().lower()
        if action not in _SEQ_ACTIONS:
            raise HTTPException(status_code=400, detail={
                "code": "bad_sequence",
                "message": f"step {i} action must be one of "
                           f"{_SEQ_ACTIONS} (act + wait/verify, "
                           "no branches/loops)",
                "retryable": False, "reobserve_required": False,
                "recovery": "use act actions plus wait/verify "
                            "guards; decide branches yourself "
                            "between sequences"})
        if action == "wait":
            from .waitcond import validate_condition
            if not isinstance(step.condition, dict):
                raise HTTPException(status_code=400, detail={
                    "code": "bad_sequence",
                    "message": f"step {i} wait needs condition",
                    "retryable": False, "reobserve_required": False,
                    "recovery": "condition = {kind: window_exists|"
                                "element_exists|event|control_state"
                                "|window_gone|window_title, ...}"})
            validate_condition(step.condition)
            timeout = (_WAIT_DEFAULT_TIMEOUT if step.timeout is None
                       else float(step.timeout))
            if not 0 <= timeout <= 30:
                raise HTTPException(status_code=400, detail={
                    "code": "bad_sequence",
                    "message": f"step {i} wait timeout must be "
                               "0..30 seconds",
                    "retryable": False, "reobserve_required": False,
                    "recovery": "use timeout<=30; total wait budget "
                                "across the sequence is 30s"})
            continue
        if action == "verify":
            if not step.after:
                raise HTTPException(status_code=400, detail={
                    "code": "bad_sequence",
                    "message": f"step {i} verify needs after "
                               "predicate",
                    "retryable": False, "reobserve_required": False,
                    "recovery": "after={kind:visible|focused|"
                                "text_contains, ...}"})
            state_mod.validate_after(step.after)
            continue
        state_mod.validate_after(step.after)
        if i > 0 and deps[i] and not req.steps[i - 1].after:
            raise HTTPException(status_code=400, detail={
                "code": "bad_sequence",
                "message": f"step {i} depends_on_ui but step "
                           f"{i - 1} has no after guard",
                "retryable": False, "reobserve_required": True,
                "recovery": "add an after whitelist predicate "
                            "(visible/focused/text_contains) to "
                            "the previous step, or split and "
                            "re-observe"})


@router.post("/act/sequence", dependencies=GATED)
def act_sequence(req: ActSequenceRequest, request: Request):
    """Run homogeneous act steps server-side in ONE round trip.
    Per step: capability + fencing re-checked, own Operation
    recorded. First failure stops; completed steps are reported,
    never rolled back or replayed."""
    _validate_act_sequence(req)
    record, created = gui_ops.begin(
        "act_sequence", req.request_id,
        {"steps": len(req.steps)})
    if not created:
        return deduped_response(record)
    from .protocol import store as protocol_store
    from .security import identity_from_request
    identity = identity_from_request(request)
    agent_id = identity.agent_id if identity else None
    results = []
    try:
        for i, step in enumerate(req.steps):
            # Per-step capability + fencing (packaging gets no
            # special treatment).
            if identity is not None and not identity.has(
                    "desktop_gui"):
                raise HTTPException(status_code=403, detail={
                    "code": "CAPABILITY_DENIED",
                    "message": "capability not granted: desktop_gui",
                    "retryable": False,
                    "reobserve_required": False,
                    "recovery": "ask the owner to tick desktop_gui "
                                "on your identity card; do not "
                                "work around it"})
            if not fencing_still_valid() or activity.is_locked():
                code = "USER_TAKEOVER" if activity.is_locked() \
                    else "GUI_BUSY"
                out = {"ok": False, "code": code,
                       "completed": len(results), "stopped_at": i,
                       "reason": "lease lost or owner takeover "
                                 "mid-sequence; remaining steps "
                                 "not executed",
                       "do_not_retry": True,
                       "recovery": "stop GUI input; wait for "
                                   "resume/lease, then "
                                   "re-observe — remaining "
                                   "steps were not executed",
                       "results": results, "state": fresh_state()}
                gui_ops.finish(req.request_id, "interrupted",
                               result={"completed": len(results),
                                       "stopped_at": i})
                return out
            step_action = step.action.strip().lower()
            if step_action in _SEQ_WAIT_ACTIONS:
                from . import state as state_mod
                started = time.time()
                try:
                    if step_action == "wait":
                        from .waitcond import wait_for
                        timeout = (_WAIT_DEFAULT_TIMEOUT
                                   if step.timeout is None
                                   else float(step.timeout))
                        wres = wait_for(step.condition, timeout)
                        met = bool(wres.get("met"))
                        step_effect = ("confirmed" if met
                                       else "not_confirmed")
                        detail = {"met": met,
                                  "waited_ms": wres.get("waited_ms", 0)}
                        fail_code = "WAIT_TIMEOUT"
                        reason = (f"wait condition "
                                  f"{(step.condition or {}).get('kind')} "
                                  f"not met within {timeout}s")
                        observed = {k: wres[k] for k in
                                    ("kind", "window", "element",
                                     "elements_seen")
                                    if wres.get(k) is not None}
                    else:
                        wres = state_mod.wait_predicate(
                            step.after, int(step.wait_ms or 0))
                        met = wres.get("effect") == "confirmed"
                        step_effect = wres.get("effect", "not_confirmed")
                        detail = {"met": met, "effect": step_effect,
                                  "waited_ms": wres.get("waited_ms", 0)}
                        fail_code = "VERIFY_NOT_CONFIRMED"
                        reason = ("verify predicate not confirmed: "
                                  f"{(step.after or {}).get('kind')}")
                        observed = wres.get("observed")
                except HTTPException as exc:
                    det = exc.detail
                    protocol_store.record_execution(
                        None, kind="gui",
                        summary=f"act_sequence step {i} "
                                f"{step_action} rejected",
                        outcome="rejected", started_at=started,
                        agent_id=agent_id,
                        request_id=(f"{req.request_id}:{i}"
                                    if req.request_id else None),
                        path="/act/sequence",
                        target=f"第 {i + 1} 步 {step_action}")
                    out = {"ok": False,
                           "code": (det.get("code")
                                    if isinstance(det, dict)
                                    else "STEP_FAILED"),
                           "completed": len(results), "stopped_at": i,
                           "reason": str(det)[:300],
                           "recovery": ((det.get("recovery")
                                         if isinstance(det, dict)
                                         else None)
                                        or "re-observe, then decide; "
                                           "completed steps are not "
                                           "rolled back"),
                           "results": results, "state": fresh_state()}
                    if req.since and results:
                        out = _attach_delta(out, req.since, agent_id)
                    gui_ops.finish(req.request_id, "failed",
                                   result={"completed": len(results),
                                           "stopped_at": i})
                    return out
                protocol_store.record_execution(
                    None, kind="gui",
                    summary=(f"act_sequence step {i} {step_action} "
                             f"{'met' if met else 'not_met'}"),
                    outcome="done" if met else "failed",
                    started_at=started, agent_id=agent_id,
                    request_id=(f"{req.request_id}:{i}"
                                if req.request_id else None),
                    path="/act/sequence",
                    target=f"第 {i + 1} 步 {step_action}",
                    evidence={
                        "effect_status": step_effect,
                        "template": "act_sequence_step",
                        "source": ("wait_for"
                                   if step_action == "wait"
                                   else "after-predicate")})
                results.append({"index": i, "action": step_action,
                                "executed": True, **detail})
                if not met:
                    out = {"ok": False, "code": fail_code,
                           "completed": len(results) - 1,
                           "stopped_at": i, "reason": reason,
                           "observed": observed,
                           "recovery": "re-observe current state; "
                                       "remaining steps were not "
                                       "executed; do not blind-retry",
                           "results": results, "state": fresh_state()}
                    if req.since and len(results) > 1:
                        out = _attach_delta(out, req.since, agent_id)
                    gui_ops.finish(req.request_id, "failed",
                                   result={"completed":
                                           len(results) - 1,
                                           "stopped_at": i})
                    return out
                continue
            started = time.time()
            try:
                step = step.model_copy(update={"since": None})
                step_out = act(step, request)
            except HTTPException as exc:
                detail = exc.detail
                protocol_store.record_execution(
                    None, kind="gui",
                    summary=f"act_sequence step {i} "
                            f"{step.action} rejected",
                    outcome="rejected", started_at=started,
                    agent_id=agent_id,
                    request_id=(f"{req.request_id}:{i}"
                                if req.request_id else None),
                    path="/act/sequence",
                    target=f"第 {i + 1} 步 {step.action}")
                out = {"ok": False,
                       "code": (detail.get("code")
                                if isinstance(detail, dict)
                                else "STEP_FAILED"),
                       "completed": len(results), "stopped_at": i,
                       "reason": str(detail)[:300],
                       "recovery": (detail.get("recovery")
                                    if isinstance(detail, dict)
                                    else None)
                       or "re-observe, then decide; completed "
                          "steps are not rolled back",
                       "results": results, "state": fresh_state()}
                if req.since and results:
                    out = _attach_delta(out, req.since, agent_id)
                gui_ops.finish(req.request_id, "failed",
                               result={"completed": len(results),
                                       "stopped_at": i})
                return out
            effect = (step_out or {}).get("effect")
            protocol_store.record_execution(
                None, kind="gui",
                summary=f"act_sequence step {i} {step.action}",
                outcome="done", started_at=started,
                agent_id=agent_id,
                request_id=(f"{req.request_id}:{i}"
                            if req.request_id else None),
                path="/act/sequence",
                target=f"第 {i + 1} 步 {step.action}",
                evidence={"effect_status":
                          "confirmed" if effect == "confirmed"
                          else "insufficient",
                          "template": "act_sequence_step",
                          "source": "after-predicate"
                          if step.after else "none"})
            results.append({
                "index": i, "action": step.action,
                "executed": (step_out or {}).get("executed", True),
                "effect": effect})
            if step.after and effect != "confirmed":
                out = {"ok": False, "code": "GUARD_NOT_MET",
                       "completed": len(results), "stopped_at": i,
                       "reason": "after predicate not confirmed; "
                                 "sequence stopped before "
                                 "dependent steps",
                       "recovery": "re-observe current state; "
                                   "dependent steps were not "
                                   "executed",
                       "results": results,
                       "state_envelope": (step_out or {}).get(
                           "state_envelope"),
                       "state": fresh_state()}
                if req.since:
                    out = _attach_delta(out, req.since, agent_id)
                gui_ops.finish(req.request_id, "failed",
                               result={"completed": len(results),
                                       "stopped_at": i})
                return out
    finally:
        win_input.release_modifiers()
    gui_ops.finish(req.request_id, "done",
                   result={"completed": len(results),
                           "stopped_at": None})
    out = {"ok": True, "completed": len(results),
           "stopped_at": None, "results": results,
           "state": fresh_state(),
           **({"request_id": req.request_id,
               "deduplicated": False}
              if req.request_id else {})}
    if req.since:
        out = _attach_delta(out, req.since, agent_id)
    return out

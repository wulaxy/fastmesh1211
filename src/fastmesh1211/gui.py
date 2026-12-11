"""GUI input, window management, clipboard and desktop-state routes.

Windows-only at call time; importing this module is safe on other
platforms so configuration and API-schema tooling can run anywhere.
"""
from __future__ import annotations

import ctypes
import subprocess
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .core import logger, psutil
from .screenshot import _monitors
from .security import redact_args, require_token

router = APIRouter()

def _pyautogui():
    try:
        import pyautogui
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"pyautogui unavailable: {e}")
    pyautogui.FAILSAFE = True  # keep default on: mouse to a corner aborts
    pyautogui.PAUSE = 0.05
    return pyautogui


def _screen_size():
    pag = _pyautogui()
    w, h = pag.size()
    return int(w), int(h)


def _dpi_scale():
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        return round(dpi / 96.0, 2) if dpi else None
    except Exception:
        return None


def _check_xy(x: int, y: int):
    w, h = _screen_size()
    if not (0 <= x < w and 0 <= y < h):
        raise HTTPException(status_code=400,
                            detail=f"coordinates ({x},{y}) outside screen {w}x{h}")
    return w, h


class GuiMove(BaseModel):
    x: int
    y: int


class GuiClick(BaseModel):
    x: int
    y: int
    button: str = "left"
    clicks: int = 1


class GuiType(BaseModel):
    text: str


class GuiKey(BaseModel):
    keys: list[str] | None = None
    key: str | None = None


_KEY_ALIASES = {
    "return": "enter", "esc": "esc", "escape": "esc", "control": "ctrl",
    "windows": "win", "win": "win", "spacebar": "space", "del": "delete",
    "pageup": "pgup", "pagedown": "pgdn", "page_up": "pgup", "page_down": "pgdn",
}


def _normalize_key(k: str) -> str:
    k = str(k).strip().lower()
    k = _KEY_ALIASES.get(k, k)
    return k


def _sendinput_unicode(text: str) -> bool:
    """Type Unicode text via SendInput KEYEVENTF_UNICODE. Returns False on failure."""
    try:
        from ctypes import wintypes

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_ulonglong)]

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_ulonglong)]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                        ("wParamH", wintypes.WORD)]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

        KEYEVENTF_UNICODE = 0x0004
        KEYEVENTF_KEYUP = 0x0002
        user32 = ctypes.windll.user32
        for ch in text:
            for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
                inp = INPUT()
                inp.type = 1  # INPUT_KEYBOARD
                inp.u.ki.wVk = 0
                inp.u.ki.wScan = ord(ch)
                inp.u.ki.dwFlags = flags
                inp.u.ki.time = 0
                inp.u.ki.dwExtraInfo = 0
                sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
                if sent != 1:
                    return False
        return True
    except Exception:
        return False


def _clipboard_apis():
    user32=ctypes.windll.user32; kernel32=ctypes.windll.kernel32
    # 64-bit: handles/pointers must not be truncated to int.
    kernel32.GlobalAlloc.restype=ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes=[ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalLock.restype=ctypes.c_void_p
    kernel32.GlobalLock.argtypes=[ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes=[ctypes.c_void_p]
    kernel32.GlobalFree.restype=ctypes.c_void_p
    kernel32.GlobalFree.argtypes=[ctypes.c_void_p]
    user32.GetClipboardData.restype=ctypes.c_void_p
    user32.GetClipboardData.argtypes=[ctypes.c_uint]
    user32.SetClipboardData.restype=ctypes.c_void_p
    user32.SetClipboardData.argtypes=[ctypes.c_uint, ctypes.c_void_p]
    return user32, kernel32

def _get_clipboard_text():
    CF_UNICODETEXT=13
    user32,kernel32=_clipboard_apis()
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT): return None
        if not user32.OpenClipboard(None): return None
        try:
            h=user32.GetClipboardData(CF_UNICODETEXT)
            if not h: return None
            ptr=kernel32.GlobalLock(h)
            if not ptr: return None
            try: return ctypes.wstring_at(ptr)
            finally: kernel32.GlobalUnlock(h)
        finally: user32.CloseClipboard()
    except Exception:
        return None

def _set_clipboard_text(text):
    CF_UNICODETEXT=13; GMEM_MOVEABLE=0x0002
    user32,kernel32=_clipboard_apis()
    if text is None:
        # clear what we put there
        try:
            if user32.OpenClipboard(None):
                try: user32.EmptyClipboard()
                finally: user32.CloseClipboard()
        except Exception: pass
        return
    data=(text+"\x00").encode("utf-16-le")
    hmem=kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not hmem: return
    locked=kernel32.GlobalLock(hmem)
    if not locked: kernel32.GlobalFree(hmem); return
    ctypes.memmove(locked, data, len(data)); kernel32.GlobalUnlock(hmem)
    try:
        if not user32.OpenClipboard(None): kernel32.GlobalFree(hmem); return
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(CF_UNICODETEXT, hmem): kernel32.GlobalFree(hmem)
        finally: user32.CloseClipboard()
    except Exception:
        pass

def _type_via_clipboard(text: str):
    """Fallback: clipboard + Ctrl+V, then restore previous text clipboard."""
    previous=_get_clipboard_text()
    if previous is None:
        # Do not destroy a non-text clipboard (e.g. an image) we cannot restore.
        try:
            user32,_=_clipboard_apis()
            if user32.CountClipboardFormats()>0:
                raise RuntimeError("clipboard holds non-text content; refusing clipboard fallback")
        except RuntimeError:
            raise
        except Exception:
            pass
    try:
        _set_clipboard_text(text)
        pag=_pyautogui(); pag.hotkey("ctrl","v")
        time.sleep(0.3)
    finally:
        _set_clipboard_text(previous)


@router.get("/gui/screen", dependencies=[Depends(require_token)])
def gui_screen():
    w, h = _screen_size()
    return {"width": w, "height": h, "dpi_scale": _dpi_scale(),
            "monitors": _monitors()}


@router.post("/gui/move", dependencies=[Depends(require_token)])
def gui_move(req: GuiMove):
    w, h = _check_xy(req.x, req.y)
    pag = _pyautogui()
    pag.moveTo(req.x, req.y, duration=0.1)
    pos = pag.position()
    logger.info("gui move x=%d y=%d -> %s", req.x, req.y, pos)
    return {"x": int(pos.x), "y": int(pos.y), "width": w, "height": h}


@router.post("/gui/click", dependencies=[Depends(require_token)])
def gui_click(req: GuiClick):
    button = req.button.lower()
    if button not in ("left", "right", "middle"):
        raise HTTPException(status_code=400, detail=f"unknown button: {req.button}")
    if req.clicks not in (1, 2):
        raise HTTPException(status_code=400, detail="clicks must be 1 or 2")
    w, h = _check_xy(req.x, req.y)
    pag = _pyautogui()
    pag.click(x=req.x, y=req.y, clicks=req.clicks, button=button)
    pos = pag.position()
    logger.info("gui click x=%d y=%d button=%s clicks=%d", req.x, req.y, button, req.clicks)
    return {"x": int(pos.x), "y": int(pos.y), "button": button,
            "clicks": req.clicks, "width": w, "height": h}


@router.post("/gui/type", dependencies=[Depends(require_token)])
def gui_type(req: GuiType):
    if not req.text:
        raise HTTPException(status_code=400, detail="text must not be empty")
    method = "sendinput"
    if not _sendinput_unicode(req.text):
        _type_via_clipboard(req.text)
        method = "clipboard"
    logger.info("gui type chars=%d method=%s", len(req.text), method)
    return {"chars": len(req.text), "method": method}


@router.post("/gui/key", dependencies=[Depends(require_token)])
def gui_key(req: GuiKey):
    keys = None
    if req.keys:
        keys = [_normalize_key(k) for k in req.keys]
    elif req.key:
        keys = [_normalize_key(req.key)]
    else:
        raise HTTPException(status_code=400, detail="provide keys or key")
    pag = _pyautogui()
    valid = set(getattr(pag, "KEYBOARD_KEYS", []))
    for k in keys:
        if valid and k not in valid:
            raise HTTPException(status_code=400, detail=f"unknown key: {k}")
    if len(keys) == 1:
        pag.press(keys[0])
    else:
        pag.hotkey(*keys)
    logger.info("gui key keys=%s", keys)
    return {"keys": keys}


# ---------------------------------------------------------------- phase 4

def _window_info(hwnd):
    """Info dict for one top-level window hwnd (int)."""
    user32 = ctypes.windll.user32
    hwnd = int(hwnd)
    length = user32.GetWindowTextLengthW(hwnd)
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
    pid = ctypes.wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    name = ""
    if psutil is not None and pid.value:
        try:
            name = psutil.Process(pid.value).name()
        except Exception:
            name = ""
    rect = ctypes.wintypes.RECT()
    has_rect = bool(user32.GetWindowRect(hwnd, ctypes.byref(rect)))
    return {
        "hwnd": hwnd,
        "title": title,
        "pid": int(pid.value),
        "process": name,
        "visible": bool(user32.IsWindowVisible(hwnd)),
        "minimized": bool(user32.IsIconic(hwnd)),
        "foreground": int(user32.GetForegroundWindow() or 0) == hwnd,
        "rect": ({"x": int(rect.left), "y": int(rect.top),
                  "width": int(rect.right - rect.left),
                  "height": int(rect.bottom - rect.top)} if has_rect else None),
    }


def _enum_windows(include_hidden=False):
    user32 = ctypes.windll.user32
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    out = []

    def callback(hwnd, _lparam):
        if not include_hidden and not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        out.append(_window_info(hwnd))
        return True

    if not user32.EnumWindows(EnumWindowsProc(callback), 0):
        raise HTTPException(status_code=500, detail="EnumWindows failed")
    return out


@router.get("/gui/windows", dependencies=[Depends(require_token)])
def gui_windows():
    # Read-only enumeration via Win32 EnumWindows; never activates/closes anything.
    titles = _enum_windows(include_hidden=False)
    logger.info("gui windows count=%d", len(titles))
    return {"windows": titles, "count": len(titles)}


class GuiFocus(BaseModel):
    hwnd: int | None = None
    title_contains: str | None = None
    process: str | None = None


def _activate_window(hwnd: int) -> bool:
    """Restore (if minimized/hidden) and bring window to foreground.
    Standard AttachThreadInput technique; no elevation. Returns True if
    the window is foreground afterwards."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    SW_SHOW, SW_RESTORE, SW_SHOWNORMAL = 5, 9, 1
    if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        # Tray-hidden apps (e.g. Flutter window_manager) often ignore a
        # plain SW_RESTORE; try show + restore + SC_RESTORE in sequence.
        user32.ShowWindow(hwnd, SW_SHOW)
        user32.ShowWindow(hwnd, SW_RESTORE)
        WM_SYSCOMMAND, SC_RESTORE = 0x0112, 0xF120
        user32.PostMessageW(hwnd, WM_SYSCOMMAND, SC_RESTORE, 0)
        time.sleep(0.2)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_SHOWNORMAL)
    fg = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    target_tid = user32.GetWindowThreadProcessId(hwnd, None)
    attached = []
    try:
        for tid in {fg_tid, target_tid}:
            if tid and tid != cur_tid:
                if user32.AttachThreadInput(cur_tid, tid, True):
                    attached.append(tid)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        for tid in attached:
            user32.AttachThreadInput(cur_tid, tid, False)
    time.sleep(0.3)
    return (int(user32.GetForegroundWindow() or 0) == int(hwnd)
            and not user32.IsIconic(hwnd))


@router.post("/gui/focus", dependencies=[Depends(require_token)])
def gui_focus(req: GuiFocus):
    if req.hwnd is None and not req.title_contains and not req.process:
        raise HTTPException(status_code=400,
                            detail="provide hwnd, title_contains or process")
    candidates = _enum_windows(include_hidden=True)
    match = None
    if req.hwnd is not None:
        match = next((w for w in candidates if w["hwnd"] == req.hwnd), None)
        if match is None and ctypes.windll.user32.IsWindow(req.hwnd):
            match = _window_info(req.hwnd)
    else:
        pool = candidates
        if req.title_contains:
            needle = req.title_contains.lower()
            pool = [w for w in pool if needle in w["title"].lower()]
        if req.process:
            proc = req.process.lower()
            exact = [w for w in pool if w["process"].lower() == proc]
            pool = exact or [w for w in pool if proc in w["process"].lower()]
        # Prefer visible, non-minimized windows first.
        pool.sort(key=lambda w: (not w["visible"], w["minimized"]))
        match = pool[0] if pool else None
    if match is None:
        raise HTTPException(status_code=404, detail="window not found")
    achieved = _activate_window(match["hwnd"])
    info = _window_info(match["hwnd"])
    logger.info("gui focus hwnd=%d title=%r process=%s foreground=%s",
                info["hwnd"], info["title"][:80], info["process"], achieved)
    return {"window": info, "foreground": achieved}


class GuiScroll(BaseModel):
    x: int
    y: int
    amount: int
    horizontal: bool = False


@router.post("/gui/scroll", dependencies=[Depends(require_token)])
def gui_scroll(req: GuiScroll):
    if req.amount == 0 or abs(req.amount) > 10000:
        raise HTTPException(status_code=400, detail="amount must be non-zero, |amount| <= 10000")
    w, h = _check_xy(req.x, req.y)
    pag = _pyautogui()
    pag.moveTo(req.x, req.y, duration=0.1)
    if req.horizontal:
        if not hasattr(pag, "hscroll"):
            raise HTTPException(status_code=500, detail="horizontal scroll unavailable")
        pag.hscroll(req.amount, x=req.x, y=req.y)
    else:
        pag.scroll(req.amount, x=req.x, y=req.y)
    logger.info("gui scroll x=%d y=%d amount=%d horizontal=%s",
                req.x, req.y, req.amount, req.horizontal)
    return {"x": req.x, "y": req.y, "amount": req.amount,
            "horizontal": req.horizontal, "width": w, "height": h}


class GuiDrag(BaseModel):
    x1: int
    y1: int
    x2: int
    y2: int
    duration: float = 0.5
    button: str = "left"


@router.post("/gui/drag", dependencies=[Depends(require_token)])
def gui_drag(req: GuiDrag):
    button = req.button.lower()
    if button not in ("left", "right", "middle"):
        raise HTTPException(status_code=400, detail=f"unknown button: {req.button}")
    if not (0 <= req.duration <= 10):
        raise HTTPException(status_code=400, detail="duration must be 0..10 seconds")
    _check_xy(req.x1, req.y1)
    w, h = _check_xy(req.x2, req.y2)
    pag = _pyautogui()
    pag.moveTo(req.x1, req.y1, duration=0.1)
    pag.dragTo(req.x2, req.y2, duration=req.duration, button=button)
    pos = pag.position()
    logger.info("gui drag (%d,%d)->(%d,%d) button=%s duration=%.2f",
                req.x1, req.y1, req.x2, req.y2, button, req.duration)
    return {"x1": req.x1, "y1": req.y1, "x2": req.x2, "y2": req.y2,
            "button": button, "duration": req.duration,
            "x": int(pos.x), "y": int(pos.y), "width": w, "height": h}


class GuiClipboard(BaseModel):
    text: str


@router.get("/gui/clipboard", dependencies=[Depends(require_token)])
def gui_clipboard_get():
    text = _get_clipboard_text()
    formats = 0
    try:
        user32, _ = _clipboard_apis()
        formats = int(user32.CountClipboardFormats())
    except Exception:
        pass
    # Audit: length only, never content.
    logger.info("gui clipboard get has_text=%s chars=%d formats=%d",
                text is not None, len(text or ""), formats)
    return {"text": text, "has_text": text is not None,
            "chars": len(text or ""), "formats": formats}


@router.post("/gui/clipboard", dependencies=[Depends(require_token)])
def gui_clipboard_set(req: GuiClipboard):
    _set_clipboard_text(req.text)
    time.sleep(0.1)
    back = _get_clipboard_text()
    ok = (back == req.text) or (req.text == "" and back in ("", None))
    # Audit: length only, never content.
    logger.info("gui clipboard set chars=%d ok=%s", len(req.text), ok)
    if not ok:
        raise HTTPException(status_code=500, detail="clipboard set could not be verified")
    return {"chars": len(req.text), "ok": True}


class GuiLaunch(BaseModel):
    program: str
    args: list[str] = Field(default_factory=list)
    wait_title_contains: str | None = None
    timeout: float = 15


@router.post("/gui/launch", dependencies=[Depends(require_token)])
def gui_launch(req: GuiLaunch):
    if not req.program.strip():
        raise HTTPException(status_code=400, detail="program must not be empty")
    timeout = max(1.0, min(60.0, float(req.timeout)))
    creationflags = 0
    for name in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP", "CREATE_BREAKAWAY_FROM_JOB"):
        creationflags |= getattr(subprocess, name, 0)
    try:
        proc = subprocess.Popen(
            [req.program, *req.args],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=creationflags)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"program not found: {req.program}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"launch failed: {e}")
    needle = (req.wait_title_contains or "").lower()
    proc_name = Path(req.program).name.lower()
    t0 = time.time()
    found = None
    while time.time() - t0 < timeout:
        for win in _enum_windows(include_hidden=True):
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
    return {"pid": proc.pid, "found": found is not None,
            "window": found, "waited_ms": waited_ms}


def _input_desktop_name():
    """Name of the current input desktop ('Default', 'Winlogon', ...),
    or (None, error_code) if it cannot be opened (secure desktop)."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    DESKTOP_SWITCHDESKTOP = 0x0100
    UOI_NAME = 2
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    handle = user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
    if not handle:
        return None, int(kernel32.GetLastError())
    try:
        needed = ctypes.wintypes.DWORD()
        user32.GetUserObjectInformationW(ctypes.c_void_p(handle), UOI_NAME,
                                        None, 0, ctypes.byref(needed))
        if not needed.value:
            return None, int(kernel32.GetLastError())
        buf = ctypes.create_unicode_buffer(needed.value // 2 + 1)
        if not user32.GetUserObjectInformationW(
                ctypes.c_void_p(handle), UOI_NAME, buf,
                needed.value, ctypes.byref(needed)):
            return None, int(kernel32.GetLastError())
        return buf.value, 0
    finally:
        user32.CloseDesktop(ctypes.c_void_p(handle))


@router.get("/gui/state", dependencies=[Depends(require_token)])
def gui_state():
    user32 = ctypes.windll.user32
    desktop_name, err = _input_desktop_name()
    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    foreground = _window_info(fg_hwnd) if fg_hwnd else None
    fg_process = (foreground or {}).get("process", "").lower()
    if desktop_name is None:
        state, detail = "secure_desktop_or_unavailable", f"OpenInputDesktop failed (error {err})"
    elif desktop_name == "Default":
        state, detail = "normal", "input desktop is Default"
    elif desktop_name == "Winlogon":
        if fg_process == "consent.exe":
            state, detail = "secure_desktop_or_unavailable", "UAC consent prompt on secure desktop"
        elif fg_process == "logonui.exe":
            state, detail = "locked", "logon UI on Winlogon desktop"
        else:
            state = "secure_desktop_or_unavailable"
            detail = "Winlogon desktop active (locked or UAC; cannot distinguish)"
    else:
        state, detail = "unknown", f"unexpected input desktop: {desktop_name}"
    try:
        w, h = _screen_size()
        screen = {"width": w, "height": h, "dpi_scale": _dpi_scale()}
    except Exception:
        screen = None
    logger.info("gui state state=%s desktop=%s foreground_process=%s",
                state, desktop_name, fg_process)
    return {"state": state, "detail": detail, "desktop_name": desktop_name,
            "foreground_window": foreground, "screen": screen,
            "monitors": _monitors()}

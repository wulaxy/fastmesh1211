"""Win32 window enumeration, activation and desktop-state helpers.

Split out of gui.py (0.8.1) so route handlers stay small. Windows-only
at call time; importing is safe anywhere.
"""
from __future__ import annotations

import ctypes
import time

from fastapi import HTTPException

from .core import psutil


def dpi_scale() -> float | None:
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        return round(dpi / 96.0, 2) if dpi else None
    except Exception:
        return None


def window_info(hwnd: int) -> dict:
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


def enum_windows(include_hidden: bool = False) -> list[dict]:
    user32 = ctypes.windll.user32
    proc_type = ctypes.WINFUNCTYPE(
        ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    out: list[dict] = []

    def callback(hwnd, _lparam):
        if not include_hidden and not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        out.append(window_info(hwnd))
        return True

    if not user32.EnumWindows(proc_type(callback), 0):
        raise HTTPException(status_code=500, detail="EnumWindows failed")
    return out


def activate_window(hwnd: int) -> bool:
    """Restore (if minimized/hidden) and bring window to foreground.

    Standard AttachThreadInput technique; no elevation. Returns True if
    the window is foreground afterwards.
    """
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    sw_show, sw_restore, sw_shownormal = 5, 9, 1
    if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
        # Tray-hidden apps (e.g. Flutter window_manager) often ignore a
        # plain SW_RESTORE; try show + restore + SC_RESTORE in sequence.
        user32.ShowWindow(hwnd, sw_show)
        user32.ShowWindow(hwnd, sw_restore)
        wm_syscommand, sc_restore = 0x0112, 0xF120
        user32.PostMessageW(hwnd, wm_syscommand, sc_restore, 0)
        time.sleep(0.2)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, sw_shownormal)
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


def input_desktop_name() -> tuple[str | None, int]:
    """Name of the current input desktop ('Default', 'Winlogon', ...),
    or (None, error_code) if it cannot be opened (secure desktop)."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    desktop_switchdesktop = 0x0100
    uoi_name = 2
    user32.OpenInputDesktop.restype = ctypes.c_void_p
    handle = user32.OpenInputDesktop(0, False, desktop_switchdesktop)
    if not handle:
        return None, int(kernel32.GetLastError())
    try:
        needed = ctypes.wintypes.DWORD()
        user32.GetUserObjectInformationW(ctypes.c_void_p(handle), uoi_name,
                                        None, 0, ctypes.byref(needed))
        if not needed.value:
            return None, int(kernel32.GetLastError())
        buf = ctypes.create_unicode_buffer(needed.value // 2 + 1)
        if not user32.GetUserObjectInformationW(
                ctypes.c_void_p(handle), uoi_name, buf,
                needed.value, ctypes.byref(needed)):
            return None, int(kernel32.GetLastError())
        return buf.value, 0
    finally:
        user32.CloseDesktop(ctypes.c_void_p(handle))


def window_command(hwnd: int, action: str) -> bool:
    """focus/minimize/maximize/restore/close via Win32."""
    user32 = ctypes.windll.user32
    hwnd = int(hwnd)
    if action == "focus":
        return activate_window(hwnd)
    if action == "minimize":
        return bool(user32.ShowWindow(hwnd, 6))  # SW_MINIMIZE
    if action == "maximize":
        return bool(user32.ShowWindow(hwnd, 3))  # SW_MAXIMIZE
    if action == "restore":
        return bool(user32.ShowWindow(hwnd, 9))  # SW_RESTORE
    if action == "close":
        return bool(user32.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE
    return False

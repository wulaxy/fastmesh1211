"""Win32 clipboard text helpers. Split out of gui.py (0.8.1).

Clipboard content is private: callers log lengths only, never content.
"""
from __future__ import annotations

import ctypes
import time

from . import win_input

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002


def _apis():
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    # 64-bit: handles/pointers must not be truncated to int.
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    return user32, kernel32


def get_text() -> str | None:
    user32, kernel32 = _apis()
    try:
        if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return None
        if not user32.OpenClipboard(None):
            return None
        try:
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return None
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return None


def sequence_number() -> int:
    """GetClipboardSequenceNumber: increments on every clipboard
    change, whoever made it. copy_reply uses it to prove the
    clipboard is still exactly what its copy produced."""
    try:
        user32, _ = _apis()
        return int(user32.GetClipboardSequenceNumber())
    except Exception:
        return 0


def format_count() -> int:
    try:
        user32, _ = _apis()
        return int(user32.CountClipboardFormats())
    except Exception:
        return 0


def set_text(text: str | None) -> None:
    user32, kernel32 = _apis()
    if text is None:
        # Clear what we put there.
        try:
            if user32.OpenClipboard(None):
                try:
                    user32.EmptyClipboard()
                finally:
                    user32.CloseClipboard()
        except Exception:
            pass
        return
    data = (text + "\x00").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
    if not hmem:
        return
    locked = kernel32.GlobalLock(hmem)
    if not locked:
        kernel32.GlobalFree(hmem)
        return
    ctypes.memmove(locked, data, len(data))
    kernel32.GlobalUnlock(hmem)
    try:
        if not user32.OpenClipboard(None):
            kernel32.GlobalFree(hmem)
            return
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(_CF_UNICODETEXT, hmem):
                kernel32.GlobalFree(hmem)
        finally:
            user32.CloseClipboard()
    except Exception:
        pass


def type_via_clipboard(text: str) -> None:
    """Fallback typing: clipboard + Ctrl+V, then restore prior text."""
    previous = get_text()
    if previous is None and format_count() > 0:
        # Do not destroy a non-text clipboard (e.g. an image) we cannot
        # restore.
        raise RuntimeError(
            "clipboard holds non-text content; refusing clipboard fallback")
    try:
        set_text(text)
        win_input.press_keys(["ctrl", "v"])
        time.sleep(0.3)
    finally:
        set_text(previous)

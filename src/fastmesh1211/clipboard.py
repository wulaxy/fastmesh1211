"""Win32 clipboard text helpers. Split out of gui.py (0.8.1).

Clipboard content is private: callers log lengths only, never content.

All ctypes signatures are declared with pointer-sized types: on
64-bit Windows an undeclared GlobalAlloc/GlobalLock truncates the
handle to a C int, GlobalLock then returns NULL and the copy fails
(0.10.33: the panel's private copy of this logic did exactly that,
after EmptyClipboard had already destroyed the previous content).
Every caller must go through here instead of rolling its own.
"""
from __future__ import annotations

import ctypes
import time

from . import win_input

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
# Another app holding the clipboard open is routine and transient;
# a single OpenClipboard attempt fails spuriously under contention.
_OPEN_ATTEMPTS = 20
_OPEN_DELAY = 0.025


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
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    return user32, kernel32


def _open(user32) -> bool:
    for attempt in range(_OPEN_ATTEMPTS):
        if user32.OpenClipboard(None):
            return True
        if attempt + 1 < _OPEN_ATTEMPTS:
            time.sleep(_OPEN_DELAY)
    return False


def get_text() -> str | None:
    user32, kernel32 = _apis()
    try:
        if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return None
        if not _open(user32):
            return None
        try:
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return None
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                size = kernel32.GlobalSize(handle)
                raw = ctypes.string_at(ptr, size - size % 2)
                # Explicit UTF-16LE: wstring_at depends on the
                # platform wchar width (2 on Windows, 4 elsewhere).
                return raw.decode("utf-16-le", errors="replace") \
                    .split("\x00", 1)[0]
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


def set_text(text: str | None) -> bool:
    """Replace the clipboard with text (None clears). Returns True
    only when Windows accepted the data; callers that report
    success to the owner must check it (and ideally read back).

    The replacement block is fully built before EmptyClipboard, so
    an allocation failure leaves the previous clipboard intact.
    """
    user32, kernel32 = _apis()
    if text is None:
        try:
            if not _open(user32):
                return False
            try:
                return bool(user32.EmptyClipboard())
            finally:
                user32.CloseClipboard()
        except Exception:
            return False
    data = (text + "\x00").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
    if not hmem:
        return False
    locked = kernel32.GlobalLock(hmem)
    if not locked:
        kernel32.GlobalFree(hmem)
        return False
    ctypes.memmove(locked, data, len(data))
    kernel32.GlobalUnlock(hmem)
    try:
        if not _open(user32):
            kernel32.GlobalFree(hmem)
            return False
        try:
            if not user32.EmptyClipboard():
                kernel32.GlobalFree(hmem)
                return False
            if not user32.SetClipboardData(_CF_UNICODETEXT, hmem):
                kernel32.GlobalFree(hmem)
                return False
            return True
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


def copy_text(text: str) -> bool:
    """Set + read back: True only if the clipboard now holds
    exactly this text. The panel copy button reports from this."""
    return set_text(text) and get_text() == text


def type_via_clipboard(text: str) -> None:
    """Fallback typing: clipboard + Ctrl+V, then restore prior text."""
    previous = get_text()
    if previous is None and format_count() > 0:
        # Do not destroy a non-text clipboard (e.g. an image) we cannot
        # restore.
        raise RuntimeError(
            "clipboard holds non-text content; refusing clipboard fallback")
    try:
        if not copy_text(text):
            # Never Ctrl+V on an unverified clipboard: it would paste
            # whatever the owner had copied before into the target.
            raise RuntimeError("clipboard set could not be verified; "
                               "refusing to paste")
        win_input.press_keys(["ctrl", "v"])
        time.sleep(0.3)
    finally:
        set_text(previous)

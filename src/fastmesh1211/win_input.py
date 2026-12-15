"""Native Win32 mouse/keyboard input via ctypes (no pyautogui).

Replaces the pyautogui dependency (which pulled in Pillow-adjacent GUI
stack, mouseinfo, pygetwindow, pytweening, pyscreeze, ...) with direct
SendInput calls.  Mouse moves go through SendInput (not SetCursorPos)
so the low-level hook in overlay.py sees the LLMHF_INJECTED flag and
never mistakes the Agent's own cursor movement for the user grabbing
the mouse.  Importing is safe on any platform; calling raises
RuntimeError off Windows.
"""
from __future__ import annotations

import ctypes
import sys
import time

# Virtual-key codes for named keys (WinUser.h). Single characters are
# resolved through VkKeyScanW so layout-dependent keys work too.
_VK = {
    "backspace": 0x08, "tab": 0x09, "clear": 0x0C, "enter": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "alt": 0x12, "pause": 0x13,
    "capslock": 0x14, "esc": 0x1B, "space": 0x20,
    "pgup": 0x21, "pgdn": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E,
    "win": 0x5B, "winleft": 0x5B, "winright": 0x5C, "apps": 0x5D,
    "lshift": 0xA0, "rshift": 0xA1, "lctrl": 0xA2, "rctrl": 0xA3,
    "lalt": 0xA4, "ralt": 0xA5,
    "numlock": 0x90, "scrolllock": 0x91,
    "numpad0": 0x60, "numpad1": 0x61, "numpad2": 0x62, "numpad3": 0x63,
    "numpad4": 0x64, "numpad5": 0x65, "numpad6": 0x66, "numpad7": 0x67,
    "numpad8": 0x68, "numpad9": 0x69,
    "multiply": 0x6A, "add": 0x6B, "subtract": 0x6D,
    "decimal": 0x6E, "divide": 0x6F,
    "semicolon": 0xBA, "equals": 0xBB, "comma": 0xBC, "minus": 0xBD,
    "period": 0xBE, "slash": 0xBF, "backquote": 0xC0,
    "bracketleft": 0xDB, "backslash": 0xDC, "bracketright": 0xDD,
    "quote": 0xDE,
    "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF,
    "medianext": 0xB0, "mediaprev": 0xB1, "mediastop": 0xB2,
    "mediaplaypause": 0xB3,
}
_VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})  # F1..F24

# Keys that need KEYEVENTF_EXTENDEDKEY to be recognised correctly.
_EXTENDED = {
    "pgup", "pgdn", "end", "home", "left", "up", "right", "down",
    "insert", "delete", "win", "winleft", "winright", "apps",
    "rctrl", "ralt", "printscreen", "divide", "numlock",
}

KEY_ALIASES = {
    "return": "enter", "escape": "esc", "control": "ctrl",
    "windows": "win", "spacebar": "space", "del": "delete",
    "pageup": "pgup", "pagedown": "pgdn",
    "page_up": "pgup", "page_down": "pgdn",
    "option": "alt", "command": "win", "super": "win", "meta": "win",
}


def normalize_key(key: str) -> str:
    k = str(key).strip().lower()
    return KEY_ALIASES.get(k, k)


def key_vk(key: str) -> int | None:
    """Virtual-key code for a (normalised) key name, or None if unknown.

    Pure function except for the single-character VkKeyScanW lookup,
    which needs Windows; named keys resolve anywhere (unit-testable).
    """
    if key in _VK:
        return _VK[key]
    if len(key) == 1:
        if sys.platform != "win32":
            # ASCII letters/digits map to their uppercase code on every
            # layout that matters here; punctuation needs VkKeyScanW.
            if key.isascii() and key.isalnum():
                return ord(key.upper())
            return None
        scan = ctypes.windll.user32.VkKeyScanW(ord(key))
        if scan == -1:
            return None
        return scan & 0xFF
    return None


def valid_keys() -> set[str]:
    return set(_VK)


def _user32():
    if sys.platform != "win32":
        raise RuntimeError("native input is only available on Windows")
    return ctypes.windll.user32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_uint), ("dwFlags", ctypes.c_uint),
                ("time", ctypes.c_uint), ("dwExtraInfo", ctypes.c_ulonglong)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_uint), ("time", ctypes.c_uint),
                ("dwExtraInfo", ctypes.c_ulonglong)]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_uint), ("wParamL", ctypes.c_ushort),
                ("wParamH", ctypes.c_ushort)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT),
                ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint), ("u", _INPUT_UNION)]


_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_HWHEEL = 0x1000
_MOUSEEVENTF_ABSOLUTE = 0x8000
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004

_BUTTON_FLAGS = {
    "left": (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
    "right": (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
    "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
}


def _send(*inputs: _INPUT) -> None:
    user32 = _user32()
    arr = (_INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise RuntimeError(
            f"SendInput sent {sent}/{len(inputs)} events "
            f"(error {ctypes.windll.kernel32.GetLastError()}); "
            "an elevated foreground window may be blocking input (UIPI)")


def _mouse_input(flags: int, data: int = 0, dx: int = 0, dy: int = 0) -> _INPUT:
    inp = _INPUT()
    inp.type = _INPUT_MOUSE
    inp.u.mi.dx = dx
    inp.u.mi.dy = dy
    inp.u.mi.mouseData = data & 0xFFFFFFFF
    inp.u.mi.dwFlags = flags
    return inp


def _scan_code(vk: int) -> int:
    """Hardware scan code for a virtual key (0 when unknown).

    SendInput chords with wScan=0 are ignored by apps that read
    scan codes instead of virtual keys (some terminals/games), so
    Ctrl+C/Ctrl+V through sequence/key must carry both.
    """
    if sys.platform != "win32":
        return 0
    try:
        return int(ctypes.windll.user32.MapVirtualKeyW(vk, 0)) & 0xFF
    except Exception:
        return 0


def _key_input(vk: int, up: bool, extended: bool) -> _INPUT:
    inp = _INPUT()
    inp.type = _INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = _scan_code(vk)
    inp.u.ki.dwFlags = ((_KEYEVENTF_EXTENDEDKEY if extended else 0)
                        | (_KEYEVENTF_KEYUP if up else 0))
    return inp


def screen_size() -> tuple[int, int]:
    user32 = _user32()
    return int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))


def cursor_pos() -> tuple[int, int]:
    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
    pt = POINT()
    if not _user32().GetCursorPos(ctypes.byref(pt)):
        raise RuntimeError("GetCursorPos failed")
    return int(pt.x), int(pt.y)


def absolute_mouse_coords(x: int, y: int, vx: int, vy: int,
                          vw: int, vh: int) -> tuple[int, int]:
    """Physical pixel -> SendInput absolute coordinate (0..65535
    across the virtual desktop).  Pure; unit-testable anywhere."""
    if vw <= 1 or vh <= 1:
        return 0, 0
    ax = round((int(x) - vx) * 65535 / (vw - 1))
    ay = round((int(y) - vy) * 65535 / (vh - 1))
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def _virtual_screen() -> tuple[int, int, int, int]:
    user32 = _user32()
    # SM_XVIRTUALSCREEN / Y / CX / CY
    vx = int(user32.GetSystemMetrics(76))
    vy = int(user32.GetSystemMetrics(77))
    vw = int(user32.GetSystemMetrics(78))
    vh = int(user32.GetSystemMetrics(79))
    if vw <= 0 or vh <= 0:
        w, h = screen_size()
        return 0, 0, w, h
    return vx, vy, vw, vh


def move_to(x: int, y: int) -> None:
    ax, ay = absolute_mouse_coords(int(x), int(y), *_virtual_screen())
    _send(_mouse_input(
        _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE
        | _MOUSEEVENTF_VIRTUALDESK, dx=ax, dy=ay))


def release_all_buttons() -> None:
    """Release every mouse button (user grabbed control mid-drag).
    Best-effort: never raises."""
    if sys.platform != "win32":
        return
    try:
        _send(*[_mouse_input(up) for _down, up in _BUTTON_FLAGS.values()])
    except Exception:
        pass


_MODIFIER_KEYS = ("ctrl", "alt", "shift", "win",
                  "lctrl", "rctrl", "lalt", "ralt",
                  "lshift", "rshift", "winleft", "winright")


def release_modifiers() -> None:
    """Key-up every modifier.  Best-effort, never raises.

    A chord interrupted mid-press (takeover, exception) can leave a
    modifier logically down, which then corrupts the user's own
    typing and every later agent op.  Called after sequences and
    typing so residual state never leaks across operations.
    """
    if sys.platform != "win32":
        return
    try:
        inputs = []
        for key in _MODIFIER_KEYS:
            vk = key_vk(key)
            if vk is not None:
                inputs.append(_key_input(vk, up=True,
                                         extended=key in _EXTENDED))
        if inputs:
            _send(*inputs)
    except Exception:
        pass


def click(x: int, y: int, button: str = "left", clicks: int = 1) -> None:
    down, up = _BUTTON_FLAGS[button]
    move_to(x, y)
    for i in range(clicks):
        if i:
            time.sleep(0.08)
        _send(_mouse_input(down), _mouse_input(up))


def scroll(amount: int, horizontal: bool = False) -> None:
    """amount is in wheel clicks (120 units each), sign = direction."""
    flag = _MOUSEEVENTF_HWHEEL if horizontal else _MOUSEEVENTF_WHEEL
    _send(_mouse_input(flag, data=int(amount) * 120))


def drag_to(x1: int, y1: int, x2: int, y2: int,
            duration: float = 0.5, button: str = "left",
            should_abort=None) -> None:
    """Drag; if should_abort() turns true mid-drag (user grabbed the
    mouse), release the button and raise InterruptedError instead of
    fighting the user for the cursor."""
    down, up = _BUTTON_FLAGS[button]
    move_to(x1, y1)
    _send(_mouse_input(down))
    try:
        steps = max(1, int(duration / 0.02)) if duration > 0 else 1
        for i in range(1, steps + 1):
            if should_abort is not None and should_abort():
                raise InterruptedError("drag aborted: user took over")
            move_to(round(x1 + (x2 - x1) * i / steps),
                    round(y1 + (y2 - y1) * i / steps))
            if duration > 0:
                time.sleep(duration / steps)
    finally:
        _send(_mouse_input(up))


def press_keys(keys: list[str]) -> None:
    """Press a chord: keys down in order, up in reverse order."""
    resolved = []
    for key in keys:
        vk = key_vk(key)
        if vk is None:
            raise ValueError(f"unknown key: {key}")
        resolved.append((vk, key in _EXTENDED))
    _send(*[_key_input(vk, up=False, extended=ext) for vk, ext in resolved])
    time.sleep(0.03)
    _send(*[_key_input(vk, up=True, extended=ext)
            for vk, ext in reversed(resolved)])


def type_unicode_abortable(text: str, should_abort=None) -> int:
    """Type Unicode text via SendInput KEYEVENTF_UNICODE.

    Returns the number of characters typed, or -1 when SendInput
    failed before typing anything (caller may fall back to the
    clipboard path).  Raises InterruptedError when should_abort()
    turns true mid-text (user grabbed the keyboard); the exception's
    ``chars_typed`` attribute says how much already went in.  Batches
    are per-character groups so the abort check stays responsive.
    """
    if sys.platform != "win32":
        return -1
    # Group UTF-16 code units by character so surrogate pairs are
    # never split across an abort boundary.
    char_units = [ch.encode("utf-16-le") for ch in text]
    typed = 0
    try:
        batch: list[_INPUT] = []
        batch_chars = 0

        def flush() -> None:
            nonlocal batch, batch_chars, typed
            if batch:
                _send(*batch)
                typed += batch_chars
                batch = []
                batch_chars = 0

        for units in char_units:
            if should_abort is not None and should_abort():
                # Drop the unsent batch: typing more after the user
                # grabbed the keyboard is exactly what we must not do.
                exc = InterruptedError("typing aborted: user took over")
                exc.chars_typed = typed  # type: ignore[attr-defined]
                raise exc
            for i in range(0, len(units), 2):
                code = units[i] | (units[i + 1] << 8)
                for flags in (_KEYEVENTF_UNICODE,
                              _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
                    inp = _INPUT()
                    inp.type = _INPUT_KEYBOARD
                    inp.u.ki.wScan = code
                    inp.u.ki.dwFlags = flags
                    batch.append(inp)
            batch_chars += 1
            if len(batch) >= 40:  # ~20 chars per SendInput
                flush()
        flush()
        return typed
    except InterruptedError:
        raise
    except Exception:
        return typed if typed else -1


def type_unicode(text: str) -> bool:
    """Back-compat wrapper: True when the whole text was typed."""
    try:
        return type_unicode_abortable(text) == len(text)
    except InterruptedError:
        return False

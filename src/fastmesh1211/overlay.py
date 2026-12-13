"""Agent activity overlay: top bubble + screen-edge ring + input hooks.

Two per-pixel-alpha Win32 layered windows (UpdateLayeredWindow from
PIL RGBA images, so edges are properly antialiased):

* the badge window — a small pill at top centre, always visible
  while the service runs, showing the current operation
  (``Agent 等待操作`` when idle).  Mouse-through except in the
  user-takeover state, where clicking it lets the Agent continue.
* the ring window — full-screen edge glow, only for mouse/keyboard
  takeover (breathing blue) and the user-takeover lock (steady
  amber).  Always mouse-through.

Both are always-on-top, never activate, and excluded from screen
capture (WDA_EXCLUDEFROMCAPTURE) so Agent screenshots stay clean.

The same thread installs WH_MOUSE_LL / WH_KEYBOARD_LL hooks and
feeds physical (non-injected) input into the activity manager, which
decides whether the user is grabbing control.  The Agent's own
SendInput carries the injected flag and is ignored here.
"""
from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes

GLOW = (37, 99, 235)
GLOW_SOFT = (147, 197, 253)
AMBER = (245, 158, 11)
AMBER_SOFT = (252, 211, 77)
RED = (239, 68, 68)
DOT_BLUE = (59, 130, 246)
WHITE = (255, 255, 255)

_WS_POPUP = 0x80000000
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_TOPMOST = 0x00000008
_WS_EX_NOACTIVATE = 0x08000000
_GWL_EXSTYLE = -20
_SW_HIDE = 0
_SW_SHOWNA = 8
_WM_LBUTTONUP = 0x0202
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_RBUTTONDOWN = 0x0204
_WM_MBUTTONDOWN = 0x0207
_WM_MOUSEWHEEL = 0x020A
_WM_XBUTTONDOWN = 0x020B
_WM_MOUSEHWHEEL = 0x020E
_WM_KEYDOWN = 0x0100
_WM_SYSKEYDOWN = 0x0104
_WH_MOUSE_LL = 14
_WH_KEYBOARD_LL = 13
_LLMHF_INJECTED = 0x00000001
_LLMHF_LOWER_IL_INJECTED = 0x00000002
_LLKHF_LOWER_IL_INJECTED = 0x00000002
_LLKHF_INJECTED = 0x00000010

_font_cache: dict[int, object] = {}


def _font(size: int):
    if size not in _font_cache:
        from PIL import ImageFont

        try:
            _font_cache[size] = ImageFont.truetype(
                "C:/Windows/Fonts/msyhbd.ttc", size)
        except Exception:
            _font_cache[size] = ImageFont.load_default()
    return _font_cache[size]


def _render_ring(sw: int, sh: int, color=GLOW, soft=GLOW_SOFT):
    from PIL import Image, ImageDraw, ImageFilter

    img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for inset, col, width in ((1, soft, 6), (4, color, 3)):
        d.rounded_rectangle(
            [inset, inset, sw - inset - 1, sh - inset - 1],
            radius=18, outline=col + (255,), width=width)
    img.alpha_composite(layer.filter(ImageFilter.GaussianBlur(2)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([3, 3, sw - 4, sh - 4], radius=16,
                        outline=color + (255,), width=2)
    return img


def _render_badge(text: str, dot_rgb, *, idle: bool = False,
                  outline=GLOW):
    """Pill image sized to the text.  Idle is semi-transparent so an
    always-visible bubble stays unobtrusive."""
    from PIL import Image, ImageDraw

    scale = 4
    th = 38
    font = _font(11 * scale)
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    text_w = probe.textbbox((0, 0), text, font=font)[2] / scale
    tw = max(168, int(42 + text_w + 20))
    pill = Image.new("RGBA", (tw * scale, th * scale), (0, 0, 0, 0))
    d = ImageDraw.Draw(pill)
    fill_alpha = 165 if idle else 235
    outline_alpha = 170 if idle else 255
    text_alpha = 225 if idle else 255
    d.rounded_rectangle(
        [scale, scale, tw * scale - scale, th * scale - scale],
        radius=th * scale // 2, fill=(15, 23, 42, fill_alpha),
        outline=outline + (outline_alpha,), width=scale)
    d.text((42 * scale, th * scale // 2), text, anchor="lm",
           fill=(255, 255, 255, text_alpha), font=font)
    d.ellipse([18 * scale, 13 * scale, 30 * scale, 25 * scale],
              fill=dot_rgb + (text_alpha,))
    return pill.resize((tw, th), Image.LANCZOS)


class _BlendFunction(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte),
                ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte),
                ("AlphaFormat", ctypes.c_ubyte)]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _MsllHookStruct(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


class _KbdllHookStruct(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD),
                ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


# WINFUNCTYPE only exists on Windows; fall back so the module stays
# importable on Linux (unit tests).
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_HOOKPROC = _FUNCTYPE(ctypes.c_longlong, ctypes.c_int,
                      wintypes.WPARAM, wintypes.LPARAM)


def _setup_prototypes(user32, gdi32, kernel32) -> None:
    """64-bit-safe signatures.  Without argtypes, ctypes passes
    Python ints as C int and a full 64-bit HINSTANCE/HWND overflows
    ("argument 11: int too long to convert" on CreateWindowExW)."""
    vp = ctypes.c_void_p
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = vp
    user32.RegisterClassW.argtypes = [vp]
    user32.RegisterClassW.restype = wintypes.UINT
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
        wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, vp, vp, vp, vp]
    user32.CreateWindowExW.restype = vp
    user32.DefWindowProcW.argtypes = [vp, wintypes.UINT,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = ctypes.c_longlong
    user32.ShowWindow.argtypes = [vp, ctypes.c_int]
    user32.DestroyWindow.argtypes = [vp]
    user32.SetWindowDisplayAffinity.argtypes = [vp, wintypes.DWORD]
    user32.GetDC.argtypes = [vp]
    user32.GetDC.restype = vp
    user32.ReleaseDC.argtypes = [vp, vp]
    user32.UpdateLayeredWindow.argtypes = [
        vp, vp, ctypes.POINTER(wintypes.POINT),
        ctypes.POINTER(wintypes.SIZE), vp,
        ctypes.POINTER(wintypes.POINT), wintypes.DWORD,
        ctypes.POINTER(_BlendFunction), wintypes.DWORD]
    user32.SetWindowPos.argtypes = [vp, vp, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int,
                                    wintypes.UINT]
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), vp,
                                    wintypes.UINT, wintypes.UINT,
                                    wintypes.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_longlong
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, vp,
                                         wintypes.DWORD]
    user32.SetWindowsHookExW.restype = vp
    user32.CallNextHookEx.argtypes = [vp, ctypes.c_int,
                                      wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_longlong
    user32.UnhookWindowsHookEx.argtypes = [vp]
    for name in ("SetWindowLongPtrW", "GetWindowLongPtrW",
                 "SetWindowLongW", "GetWindowLongW"):
        fn = getattr(user32, name, None)
        if fn is not None:
            fn.argtypes = [vp, ctypes.c_int, ctypes.c_longlong] \
                if name.startswith("Set") else [vp, ctypes.c_int]
            fn.restype = ctypes.c_longlong
    gdi32.CreateCompatibleDC.argtypes = [vp]
    gdi32.CreateCompatibleDC.restype = vp
    gdi32.CreateDIBSection.argtypes = [
        vp, vp, wintypes.UINT, ctypes.POINTER(vp), vp, wintypes.DWORD]
    gdi32.CreateDIBSection.restype = vp
    gdi32.SelectObject.argtypes = [vp, vp]
    gdi32.SelectObject.restype = vp
    gdi32.DeleteObject.argtypes = [vp]
    gdi32.DeleteDC.argtypes = [vp]


class _LayeredWindow:
    """One layered, topmost, capture-excluded window with a cached
    DIB so ring breathing only re-presents with a new constant alpha
    instead of re-rendering a full-screen image every frame."""

    def __init__(self, user32, gdi32, kernel32, class_name: str,
                 x: int, y: int, w: int, h: int, on_click=None):
        self.user32, self.gdi32 = user32, gdi32
        self.x, self.y, self.w, self.h = x, y, w, h
        self.visible = False
        self.clickable = False
        self._alpha = 255
        self._mem_dc = None
        self._bmp = None
        self._old = None
        self._on_click = on_click

        wndproc_type = ctypes.WINFUNCTYPE(
            ctypes.c_longlong, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == _WM_LBUTTONUP and self._on_click is not None:
                try:
                    self._on_click()
                except Exception:
                    pass
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._proc = wndproc_type(wndproc)

        class WNDCLASS(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT),
                        ("lpfnWndProc", ctypes.c_void_p),
                        ("cbClsExtra", ctypes.c_int),
                        ("cbWndExtra", ctypes.c_int),
                        ("hInstance", wintypes.HINSTANCE),
                        ("hIcon", wintypes.HICON),
                        ("hCursor", wintypes.HANDLE),
                        ("hbrBackground", wintypes.HBRUSH),
                        ("lpszMenuName", wintypes.LPCWSTR),
                        ("lpszClassName", wintypes.LPCWSTR)]

        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASS(0, ctypes.cast(self._proc, ctypes.c_void_p), 0, 0,
                      hinst, None, None, None, None, class_name)
        user32.RegisterClassW(ctypes.byref(wc))  # may already exist
        ex_style = (_WS_EX_LAYERED | _WS_EX_TRANSPARENT
                    | _WS_EX_TOOLWINDOW | _WS_EX_TOPMOST
                    | _WS_EX_NOACTIVATE)
        self.hwnd = user32.CreateWindowExW(
            ex_style, class_name, class_name, _WS_POPUP,
            x, y, w, h, None, None, hinst, None)
        if self.hwnd:
            # WDA_EXCLUDEFROMCAPTURE: Agent screenshots stay clean.
            user32.SetWindowDisplayAffinity(self.hwnd, 0x11)

    def set_image(self, img, x: int, y: int, alpha: int = 255) -> None:
        from PIL import Image, ImageChops

        self.x, self.y = x, y
        self.w, self.h = img.size
        # UpdateLayeredWindow expects premultiplied alpha; raw RGBA
        # gives bright fringes on antialiased edges.
        r, g, b, a = img.split()
        img = Image.merge("RGBA", (
            ImageChops.multiply(r, a), ImageChops.multiply(g, a),
            ImageChops.multiply(b, a), a))
        data = img.tobytes("raw", "BGRA")
        self._release_dib()
        screen_dc = self.user32.GetDC(None)
        self._mem_dc = self.gdi32.CreateCompatibleDC(screen_dc)
        bmi = _BitmapInfoHeader(
            ctypes.sizeof(_BitmapInfoHeader), self.w, -self.h, 1, 32, 0,
            len(data), 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        self._bmp = self.gdi32.CreateDIBSection(
            self._mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits),
            None, 0)
        ctypes.memmove(bits, data, len(data))
        self._old = self.gdi32.SelectObject(self._mem_dc, self._bmp)
        self.user32.ReleaseDC(None, screen_dc)
        self.present(alpha)

    def present(self, alpha: int = 255) -> None:
        if not self.hwnd or not self._mem_dc:
            return
        self._alpha = alpha
        screen_dc = self.user32.GetDC(None)
        blend = _BlendFunction(0, 0, alpha, 1)  # AC_SRC_OVER/ALPHA
        pt_dst = wintypes.POINT(self.x, self.y)
        size = wintypes.SIZE(self.w, self.h)
        pt_src = wintypes.POINT(0, 0)
        self.user32.UpdateLayeredWindow(
            self.hwnd, screen_dc, ctypes.byref(pt_dst),
            ctypes.byref(size), self._mem_dc, ctypes.byref(pt_src),
            0, ctypes.byref(blend), 2)  # ULW_ALPHA
        self.user32.ReleaseDC(None, screen_dc)

    def _release_dib(self) -> None:
        if self._mem_dc:
            if self._old:
                self.gdi32.SelectObject(self._mem_dc, self._old)
            if self._bmp:
                self.gdi32.DeleteObject(self._bmp)
            self.gdi32.DeleteDC(self._mem_dc)
        self._mem_dc = self._bmp = self._old = None

    def show(self) -> None:
        if self.hwnd and not self.visible:
            self.user32.ShowWindow(self.hwnd, _SW_SHOWNA)
            self.visible = True

    def hide(self) -> None:
        if self.hwnd and self.visible:
            self.user32.ShowWindow(self.hwnd, _SW_HIDE)
            self.visible = False

    def set_clickable(self, clickable: bool) -> None:
        """Mouse-through normally; clickable only for the resume
        bubble so it never blocks the user's clicks otherwise."""
        if not self.hwnd or clickable == self.clickable:
            return
        self.clickable = clickable
        user32 = self.user32
        get_long = getattr(user32, "GetWindowLongPtrW",
                           user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW",
                           user32.SetWindowLongW)
        style = get_long(self.hwnd, _GWL_EXSTYLE)
        if clickable:
            style &= ~_WS_EX_TRANSPARENT
        else:
            style |= _WS_EX_TRANSPARENT
        set_long(self.hwnd, _GWL_EXSTYLE, style)
        # SWP_NOMOVE|NOSIZE|NOZORDER|NOACTIVATE|FRAMECHANGED
        user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0,
                            0x0002 | 0x0001 | 0x0004 | 0x0010 | 0x0020)

    def raise_topmost(self) -> None:
        if self.hwnd and self.visible:
            # HWND_TOPMOST, SWP_NOMOVE|NOSIZE|NOACTIVATE
            self.user32.SetWindowPos(
                self.hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0,
                0x0002 | 0x0001 | 0x0010)

    def destroy(self) -> None:
        self._release_dib()
        if self.hwnd:
            self.user32.DestroyWindow(self.hwnd)
            self.hwnd = None


class Overlay:
    """Bubble + ring + physical-input hooks, driven by the activity
    manager.  ``settings_getter()`` returns (glow, badge) booleans so
    panel toggles apply without restarting the service."""

    def __init__(self, manager=None, settings_getter=None,
                 log=None) -> None:
        if manager is None:
            from .activity import manager as default_manager

            manager = default_manager
        self.manager = manager
        self._settings_getter = settings_getter or (lambda: (True, True))
        self._log = log or (lambda *a: None)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._override: tuple[bool, bool] | None = None

    # ---------------------------------------------------------- lifecycle
    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="fastmesh-overlay", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)

    # Legacy show/hide (pre-redesign API): override visibility.
    def show(self, glow: bool = True, badge: bool = True) -> None:
        self._override = (bool(glow), bool(badge))
        self.start()

    def hide(self) -> None:
        self._override = (False, False)

    def _settings(self) -> tuple[bool, bool]:
        if self._override is not None:
            return self._override
        try:
            glow, badge = self._settings_getter()
            return bool(glow), bool(badge)
        except Exception:
            return True, True

    # ---------------------------------------------------------- hooks
    def _install_hooks(self, user32, kernel32):
        hookproc_type = _HOOKPROC
        manager = self.manager
        mouse_events = {
            _WM_MOUSEMOVE: "move",
            _WM_LBUTTONDOWN: "click",
            _WM_RBUTTONDOWN: "click",
            _WM_MBUTTONDOWN: "click",
            _WM_XBUTTONDOWN: "click",
            _WM_MOUSEWHEEL: "scroll",
            _WM_MOUSEHWHEEL: "scroll",
        }

        # Mouse-move arrives at up to ~1000Hz on gaming mice; the
        # takeover check only needs cumulative distance, so forward
        # moves at most every 25ms (or after 6px) and keep the hook
        # callback itself near-free.  Clicks/scroll/keys always pass.
        move_state = {"at": 0.0, "x": 0.0, "y": 0.0}

        def mouse_proc(n_code, wparam, lparam):
            if n_code >= 0:
                event = mouse_events.get(int(wparam))
                if event is not None:
                    info = ctypes.cast(
                        lparam, ctypes.POINTER(_MsllHookStruct)).contents
                    if event == "move":
                        now = time.monotonic()
                        dx = info.pt.x - move_state["x"]
                        dy = info.pt.y - move_state["y"]
                        if now - move_state["at"] < 0.025 \
                                and dx * dx + dy * dy < 36:
                            return user32.CallNextHookEx(
                                None, n_code, wparam, lparam)
                        move_state.update(at=now, x=float(info.pt.x),
                                          y=float(info.pt.y))
                    injected = bool(info.flags & (
                        _LLMHF_INJECTED | _LLMHF_LOWER_IL_INJECTED))
                    manager.note_physical_input(
                        event, injected=injected,
                        x=float(info.pt.x), y=float(info.pt.y))
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        def keyboard_proc(n_code, wparam, lparam):
            if n_code >= 0 and int(wparam) in (_WM_KEYDOWN,
                                               _WM_SYSKEYDOWN):
                info = ctypes.cast(
                    lparam, ctypes.POINTER(_KbdllHookStruct)).contents
                injected = bool(info.flags & (
                    _LLKHF_INJECTED | _LLKHF_LOWER_IL_INJECTED))
                manager.note_physical_input("key", injected=injected)
            return user32.CallNextHookEx(None, n_code, wparam, lparam)

        # Keep callback references alive for the thread's lifetime.
        self._mouse_proc = hookproc_type(mouse_proc)
        self._keyboard_proc = hookproc_type(keyboard_proc)
        hinst = kernel32.GetModuleHandleW(None)
        hooks = []
        for kind, proc in ((_WH_MOUSE_LL, self._mouse_proc),
                           (_WH_KEYBOARD_LL, self._keyboard_proc)):
            hook = user32.SetWindowsHookExW(kind, proc, hinst, 0)
            if hook:
                hooks.append(hook)
            else:
                self._log("overlay: failed to install hook %d", kind)
        return hooks

    # ---------------------------------------------------------- main loop
    def _run(self) -> None:
        try:
            self._run_inner()
        except Exception:
            import traceback

            self._log("overlay thread failed:\n%s",
                      traceback.format_exc())

    def _run_inner(self) -> None:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32
        _setup_prototypes(user32, gdi32, kernel32)
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)

        ring = _LayeredWindow(user32, gdi32, kernel32,
                              "FastMeshOverlayRing", 0, 0, sw, sh)
        badge = _LayeredWindow(
            user32, gdi32, kernel32, "FastMeshOverlayBadge",
            (sw - 168) // 2, 14, 168, 38,
            on_click=self.manager.request_resume)
        if not ring.hwnd or not badge.hwnd:
            self._log("overlay: window creation failed")
            return
        hooks = self._install_hooks(user32, kernel32)
        self._log("overlay: bubble+ring+hooks running (%dx%d)", sw, sh)

        badge_key = None
        ring_color = None
        ring_alpha = -1
        last_raise = 0.0
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                while user32.PeekMessageW(ctypes.byref(msg), None,
                                          0, 0, 1):  # PM_REMOVE
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                now = time.monotonic()
                glow_on, badge_on = self._settings()
                display = self.manager.display()

                # --- badge
                if badge_on:
                    if display.dot == "white_red":
                        dot = RED if int(now / 0.45) % 2 else WHITE
                    elif display.dot == "red":
                        dot = RED
                    elif display.dot == "amber":
                        dot = AMBER
                    else:
                        dot = DOT_BLUE
                    outline = (AMBER if display.kind in
                               ("user_takeover", "resuming")
                               else RED if display.dot == "red" else GLOW)
                    key = (display.text, dot, display.idle, outline, sw)
                    if key != badge_key:
                        badge_key = key
                        img = _render_badge(display.text, dot,
                                            idle=display.idle,
                                            outline=outline)
                        badge.set_image(img, (sw - img.size[0]) // 2, 14)
                    badge.set_clickable(display.clickable)
                    badge.show()
                else:
                    badge.set_clickable(False)
                    badge.hide()
                    badge_key = None

                # --- ring
                if glow_on and display.ring != "none":
                    color = AMBER if display.ring == "amber" else GLOW
                    soft = AMBER_SOFT if display.ring == "amber" \
                        else GLOW_SOFT
                    if ring_color != color:
                        ring_color = color
                        ring.set_image(_render_ring(sw, sh, color, soft),
                                       0, 0, alpha=255)
                        ring_alpha = 255
                    if display.ring == "blue":
                        # Breathing: one full cycle per breath_seconds.
                        period = max(0.4, self.manager.breath_seconds)
                        phase = (now % period) / period
                        alpha = int(150 + 105 * (
                            0.5 - 0.5 * math.cos(phase * 2 * math.pi)))
                    else:
                        alpha = 235
                    if abs(alpha - ring_alpha) >= 4:
                        ring_alpha = alpha
                        ring.present(alpha)
                    ring.show()
                else:
                    ring.hide()
                    ring_color = None
                    ring_alpha = -1

                if now - last_raise > 2.0:
                    last_raise = now
                    badge.raise_topmost()
                    ring.raise_topmost()
                    new_sw = user32.GetSystemMetrics(0)
                    new_sh = user32.GetSystemMetrics(1)
                    if (new_sw, new_sh) != (sw, sh):
                        sw, sh = new_sw, new_sh
                        ring_color = None
                        badge_key = None
                # Adaptive frame rate: breathing/flashing needs
                # ~60fps, a clickable resume bubble needs a snappy
                # message pump, idle waiting needs almost nothing.
                # A flat 100fps loop burned CPU for a static pill.
                if display.ring == "blue" or display.dot == "white_red":
                    time.sleep(0.016)
                elif display.clickable:
                    time.sleep(0.03)
                else:
                    time.sleep(0.05)
        finally:
            for hook in hooks:
                user32.UnhookWindowsHookEx(hook)
            ring.destroy()
            badge.destroy()

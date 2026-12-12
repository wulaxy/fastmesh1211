"""Agent-control indicator overlay: border glow + top pill badge.

Rendered as a per-pixel-alpha Win32 layered window
(UpdateLayeredWindow) from a PIL RGBA image, so edges are properly
antialiased. Click-through, always on top, excluded from screen
capture (WDA_EXCLUDEFROMCAPTURE) so screenshots stay clean.
"""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
from ctypes import wintypes

GLOW = (37, 99, 235)
GLOW_SOFT = (147, 197, 253)


def _render(sw: int, sh: int, glow: bool, badge: bool, dot_red: bool):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    img = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    if glow:
        layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        for inset, color, width in ((1, GLOW_SOFT, 6), (4, GLOW, 3)):
            d.rounded_rectangle(
                [inset, inset, sw - inset - 1, sh - inset - 1],
                radius=18, outline=color + (255,), width=width)
        img.alpha_composite(layer.filter(ImageFilter.GaussianBlur(2)))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([3, 3, sw - 4, sh - 4], radius=16,
                            outline=GLOW + (255,), width=2)
    if badge:
        scale = 4
        tw, th = 168, 38
        pill = Image.new("RGBA", (tw * scale, th * scale), (0, 0, 0, 0))
        d = ImageDraw.Draw(pill)
        d.rounded_rectangle(
            [scale, scale, tw * scale - scale, th * scale - scale],
            radius=th * scale // 2, fill=(15, 23, 42, 235),
            outline=GLOW + (255,), width=scale)
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc",
                                      11 * scale)
        except Exception:
            font = ImageFont.load_default()
        d.text((42 * scale, th * scale // 2), "Agent 控制中",
               anchor="lm", fill=(255, 255, 255, 255), font=font)
        pill = pill.resize((tw, th), Image.LANCZOS)
        x0, y0 = (sw - tw) // 2, 14
        img.alpha_composite(pill, (x0, y0))
        d = ImageDraw.Draw(img)
        dot = (239, 68, 68, 255) if dot_red else (255, 255, 255, 255)
        d.ellipse([x0 + 18, y0 + 13, x0 + 30, y0 + 25], fill=dot)
    return img


class Overlay:
    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None

    def show(self, glow: bool = True, badge: bool = True) -> None:
        if sys.platform != "win32" or (not glow and not badge):
            return
        self._ensure_thread()
        self._q.put(("show", glow, badge))

    def hide(self) -> None:
        if self._thread is not None:
            self._q.put(("hide",))

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)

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

        wndproc_type = ctypes.WINFUNCTYPE(
            ctypes.c_longlong, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)

        def wndproc(hwnd, msg, wparam, lparam):
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        proc = wndproc_type(wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASS(0, ctypes.cast(proc, ctypes.c_void_p), 0, 0,
                      hinst, None, None, None, None, "FastMeshOverlay")
        user32.RegisterClassW(ctypes.byref(wc))
        # WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW |
        # WS_EX_TOPMOST | WS_EX_NOACTIVATE
        ex_style = 0x80000 | 0x20 | 0x80 | 0x8 | 0x08000000
        hwnd = user32.CreateWindowExW(
            ex_style, "FastMeshOverlay", "FastMeshOverlay",
            0x80000000, 0, 0, sw, sh, None, None, hinst, None)
        if not hwnd:
            return
        user32.SetWindowDisplayAffinity(hwnd, 0x11)  # exclude capture

        class BLENDFUNCTION(ctypes.Structure):
            _fields_ = [("BlendOp", ctypes.c_byte),
                        ("BlendFlags", ctypes.c_byte),
                        ("SourceConstantAlpha", ctypes.c_byte),
                        ("AlphaFormat", ctypes.c_byte)]

        class BITMAPINFOHEADER(ctypes.Structure):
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

        def present(img) -> None:
            # UpdateLayeredWindow expects premultiplied alpha; raw
            # RGBA gives bright fringes on antialiased edges.
            from PIL import Image, ImageChops
            r, g, b, a = img.split()
            img = Image.merge("RGBA", (
                ImageChops.multiply(r, a), ImageChops.multiply(g, a),
                ImageChops.multiply(b, a), a))
            data = img.tobytes("raw", "BGRA")
            screen_dc = user32.GetDC(None)
            mem_dc = gdi32.CreateCompatibleDC(screen_dc)
            bmi = BITMAPINFOHEADER(
                ctypes.sizeof(BITMAPINFOHEADER), sw, -sh, 1, 32, 0,
                len(data), 0, 0, 0, 0)
            bits = ctypes.c_void_p()
            bmp = gdi32.CreateDIBSection(
                mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits),
                None, 0)
            ctypes.memmove(bits, data, len(data))
            old = gdi32.SelectObject(mem_dc, bmp)
            blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
            pt_dst = wintypes.POINT(0, 0)
            size = wintypes.SIZE(sw, sh)
            pt_src = wintypes.POINT(0, 0)
            user32.UpdateLayeredWindow(
                hwnd, screen_dc, ctypes.byref(pt_dst), ctypes.byref(size),
                mem_dc, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2)
            gdi32.SelectObject(mem_dc, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)

        visible = False
        glow = badge = True
        dot_red = False
        import time
        last_blink = 0.0
        msg = wintypes.MSG()
        while True:
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            try:
                while True:
                    cmd = self._q.get_nowait()
                    if cmd[0] == "show":
                        glow, badge = cmd[1], cmd[2]
                        if not visible:
                            user32.ShowWindow(hwnd, 8)  # SW_SHOWNA
                            visible = True
                        present(_render(sw, sh, glow, badge, dot_red))
                        last_blink = time.time()
                    else:
                        user32.ShowWindow(hwnd, 0)  # SW_HIDE
                        visible = False
            except queue.Empty:
                pass
            if visible and badge and time.time() - last_blink > 0.45:
                dot_red = not dot_red
                last_blink = time.time()
                present(_render(sw, sh, glow, badge, dot_red))
            time.sleep(0.05)

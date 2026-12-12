"""Agent-control indicator overlay: border glow + top badge.

Click-through, always on top, excluded from screen capture
(WDA_EXCLUDEFROMCAPTURE) so screenshots stay clean. Runs its own
tkinter thread; show/hide are thread-safe via a queue.
"""
from __future__ import annotations

import queue
import sys
import threading

GLOW = "#2563eb"
GLOW_SOFT = "#93c5fd"


class Overlay:
    def __init__(self) -> None:
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._visible = False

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
        import ctypes
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        win = tk.Toplevel(root)
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"{sw}x{sh}+0+0")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        key = "#010203"
        win.configure(bg=key)
        win.attributes("-transparentcolor", key)
        canvas = tk.Canvas(win, width=sw, height=sh, bg=key,
                           highlightthickness=0)
        canvas.pack()
        win.withdraw()

        def draw(glow: bool, badge: bool) -> None:
            canvas.delete("all")
            if glow:
                for i, color in enumerate((GLOW_SOFT, GLOW, GLOW_SOFT)):
                    inset = 2 + i * 3
                    canvas.create_rectangle(
                        inset, inset, sw - inset, sh - inset,
                        outline=color, width=3)
            if badge:
                text = "● Agent 控制中"
                tw = 150
                x0, y0 = (sw - tw) // 2, 14
                canvas.create_round_rectangle = None
                canvas.create_rectangle(
                    x0, y0, x0 + tw, y0 + 34, fill="#0f172a", outline=GLOW,
                    width=1)
                canvas.create_text(sw // 2, y0 + 17, text=text,
                                   fill="#ffffff",
                                   font=("Microsoft YaHei UI", 11, "bold"))

        def apply_win32() -> None:
            hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
            if not hwnd:
                hwnd = win.winfo_id()
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongPtrW(hwnd, -20)  # GWL_EXSTYLE
            # WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
            user32.SetWindowLongPtrW(hwnd, -20, style | 0x80000 | 0x20 | 0x80)
            # WDA_EXCLUDEFROMCAPTURE = 0x11: invisible to screenshots.
            user32.SetWindowDisplayAffinity(hwnd, 0x11)

        def pump() -> None:
            try:
                while True:
                    cmd = self._q.get_nowait()
                    if cmd[0] == "show":
                        draw(cmd[1], cmd[2])
                        win.deiconify()
                        win.attributes("-topmost", True)
                        apply_win32()
                    else:
                        win.withdraw()
            except queue.Empty:
                pass
            root.after(120, pump)

        root.after(120, pump)
        root.mainloop()

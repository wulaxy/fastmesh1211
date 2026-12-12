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
                # Supersampled pill rendered with PIL for smooth edges
                # (tkinter shapes have no antialiasing).
                from PIL import Image, ImageDraw, ImageFont, ImageTk
                scale = 4
                tw, th = 168, 38
                img = Image.new("RGB", (tw * scale, th * scale),
                                (1, 2, 3))
                d = ImageDraw.Draw(img)
                d.rounded_rectangle(
                    [scale, scale, tw * scale - scale, th * scale - scale],
                    radius=th * scale // 2, fill=(15, 23, 42),
                    outline=(37, 99, 235), width=scale)
                try:
                    font = ImageFont.truetype(
                        "C:/Windows/Fonts/msyhbd.ttc", 11 * scale)
                except Exception:
                    font = ImageFont.load_default()
                d.text((42 * scale, th * scale // 2), "Agent 控制中",
                       anchor="lm", fill=(255, 255, 255), font=font)
                img = img.resize((tw, th), Image.LANCZOS)
                photo = ImageTk.PhotoImage(img)
                canvas._badge_photo = photo
                x0, y0 = (sw - tw) // 2, 14
                canvas.create_image(x0, y0, anchor="nw", image=photo)
                canvas.create_oval(x0 + 18, y0 + 13, x0 + 30, y0 + 25,
                                   fill="#ffffff", outline="", tags="dot")

        blink = [False]

        def pump() -> None:
            if win.winfo_viewable():
                blink[0] = not blink[0]
                canvas.itemconfigure(
                    "dot", fill="#ef4444" if blink[0] else "#ffffff")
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
            root.after(450, pump)

        root.after(450, pump)
        root.mainloop()

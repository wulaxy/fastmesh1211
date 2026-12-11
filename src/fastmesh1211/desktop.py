"""Desktop shell: main window + system tray (tkinter, blue/white).

Double-clicking the exe opens this window; closing it minimises to
the tray while the background service keeps running. The service is
a separate process (see control.py), so this window can crash or
close without taking the API down. Only the tray's 退出 (with an
explicit confirmation) stops the service.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import webbrowser

try:
    import tkinter as tk
    from tkinter import messagebox, ttk
except Exception:  # pragma: no cover - headless environments
    tk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]

from . import __version__, control
from .config import load_settings
from .core import logger, settings
from .tray import TrayIcon

REPO_URL = "https://github.com/wulaxy/fastmesh1211"
API_DOC_URL = REPO_URL + "/blob/main/docs/API.md"

BLUE = "#1565c0"
BLUE_LIGHT = "#e3f0fb"
BG = "#f4f8fc"
CARD = "#ffffff"
TEXT = "#1a2b3c"
MUTED = "#607d8b"
GREEN = "#2e7d32"
GREY = "#90a4ae"
FONT = ("Microsoft YaHei UI", 10)
FONT_SMALL = ("Microsoft YaHei UI", 9)
FONT_TITLE = ("Microsoft YaHei UI", 16, "bold")
# Tray menu colours are explicit in both states so hover/selected
# text can never vanish into the highlight (real-desktop bug).
MENU_BG = "#ffffff"
MENU_FG = "#1a2b3c"
MENU_ACTIVE_BG = "#d8e8f5"
MENU_ACTIVE_FG = "#1a2b3c"

_gui_mutex = None  # keep referenced for the process lifetime


def _acquire_gui_singleton() -> bool:
    global _gui_mutex
    if sys.platform != "win32":
        return True
    try:
        _gui_mutex = ctypes.windll.kernel32.CreateMutexW(
            None, False, "Local\\FastMesh1211-gui-singleton")
        return ctypes.windll.kernel32.GetLastError() != 183
    except Exception:
        return True


class DesktopApp:
    def __init__(self, root, start_hidden: bool = False):
        self.root = root
        self.busy = False
        self.status: dict = {"running": False}
        self._notified_minimise = False
        self._show_flag_mtime = control.flag_mtime(settings, control.SHOW_FLAG)
        self._ensure_flag_mtime = control.flag_mtime(
            settings, control.ENSURE_FLAG)
        self._log_cache = ""

        root.title("FastMesh1211")
        root.geometry("780x560")
        root.minsize(700, 500)
        root.configure(bg=BG)
        icon = control.icon_path()
        if icon:
            try:
                root.iconbitmap(str(icon))
            except Exception:
                pass
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._style_titlebar(root)

        self.tray = TrayIcon(icon, "FastMesh1211 — 个人 Agent 私有内网接口",
                             is_running=lambda: self.status.get("running"))
        self.tray_ok = self.tray.start()

        self._build_ui()
        self._refresh_settings_fields()
        if start_hidden:
            root.withdraw()
        # Normal software behaviour: opening the app starts the service.
        self._run_async(self._ensure_service, quiet=True)
        root.after(400, self._poll_events)
        root.after(600, self._status_loop)
        root.after(1200, self._log_loop)

    @staticmethod
    def _style_titlebar(root) -> None:
        """White caption bar to match the light UI (Win11 DWM)."""
        if sys.platform != "win32":
            return
        try:
            root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            dwm = ctypes.windll.dwmapi
            for attr, value in ((35, 0x00FFFFFF), (36, 0x003C2B1A)):
                color = ctypes.c_int(value)
                dwm.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(color), ctypes.sizeof(color))
        except Exception:
            pass

    # ------------------------------------------------------------------ UI
    def _nav_button(self, parent, text, page):
        btn = tk.Label(parent, text=text, font=FONT, fg=TEXT,
                       bg="#f7f7f5", anchor="w", padx=14, pady=8,
                       cursor="hand2")
        btn.pack(fill="x", padx=10, pady=2)
        btn.bind("<Button-1>", lambda _e: self._show_page(page))
        self._nav[page] = btn
        return btn

    def _show_page(self, page):
        for name, frame in self._pages.items():
            frame.pack_forget()
        self._pages[page].pack(fill="both", expand=True, padx=24, pady=20)
        for name, btn in self._nav.items():
            active = name == page
            btn.configure(bg="#e8e8e6" if active else "#f7f7f5",
                          fg=TEXT)

    def _primary(self, parent, text, command):
        btn = tk.Button(parent, text=text, command=command, font=FONT,
                        bg=BLUE, fg="white", activebackground="#0d47a1",
                        activeforeground="white", relief="flat",
                        padx=18, pady=6, cursor="hand2", bd=0)
        return btn

    def _ghost(self, parent, text, command):
        return tk.Button(parent, text=text, command=command, font=FONT,
                         bg="white", fg=TEXT, activebackground=BLUE_LIGHT,
                         activeforeground=TEXT, relief="solid", bd=1,
                         padx=14, pady=5, cursor="hand2")

    def _build_ui(self) -> None:
        self._nav, self._pages = {}, {}
        sidebar = tk.Frame(self.root, bg="#f7f7f5", width=176)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Label(sidebar, text="FastMesh1211", font=("Microsoft YaHei UI", 13, "bold"),
                 fg=TEXT, bg="#f7f7f5").pack(anchor="w", padx=18, pady=(20, 2))
        tk.Label(sidebar, text=f"v{__version__}", font=FONT_SMALL,
                 fg=MUTED, bg="#f7f7f5").pack(anchor="w", padx=18, pady=(0, 18))
        for text, page in [("概览", "home"), ("设置", "settings"),
                           ("日志", "logs"), ("关于", "about")]:
            self._nav_button(sidebar, text, page)
        tk.Button(sidebar, text="退出程序", command=self.on_exit, font=FONT_SMALL,
                  bg="#f7f7f5", fg=MUTED, activebackground="#ececea",
                  activeforeground=TEXT, relief="flat", bd=0,
                  cursor="hand2").pack(side="bottom", anchor="w", padx=12, pady=16)

        content = tk.Frame(self.root, bg="white")
        content.pack(side="left", fill="both", expand=True)
        for page in ("home", "settings", "logs", "about"):
            self._pages[page] = tk.Frame(content, bg="white")

        # ---- 概览
        page = self._pages["home"]
        row = tk.Frame(page, bg="white"); row.pack(fill="x", pady=(6, 4))
        self.dot = tk.Label(row, text="●", font=("Microsoft YaHei UI", 20),
                            fg=GREY, bg="white")
        self.dot.pack(side="left")
        self.status_label = tk.Label(row, text="正在检测…",
                                     font=("Microsoft YaHei UI", 20, "bold"),
                                     fg=TEXT, bg="white")
        self.status_label.pack(side="left", padx=(6, 0))
        self.info_label = tk.Label(page, text="", font=FONT, fg=MUTED,
                                   bg="white", anchor="w")
        self.info_label.pack(fill="x", pady=(0, 22))
        btns = tk.Frame(page, bg="white"); btns.pack(fill="x")
        self.start_btn = self._primary(btns, "启动", self.on_start)
        self.stop_btn = self._ghost(btns, "停止", self.on_stop)
        self.restart_btn = self._ghost(btns, "重启", self.on_restart)
        for btn in (self.start_btn, self.stop_btn, self.restart_btn):
            btn.pack(side="left", padx=(0, 10))
        tk.Label(page, text="关闭窗口后在托盘继续运行",
                 font=FONT_SMALL, fg=GREY, bg="white").pack(anchor="w", pady=(26, 0))

        # ---- 设置
        page = self._pages["settings"]
        tk.Label(page, text="设置", font=("Microsoft YaHei UI", 16, "bold"),
                 fg=TEXT, bg="white").pack(anchor="w", pady=(0, 18))
        self.autostart_var = tk.BooleanVar(value=control.autostart_enabled())
        ttk.Checkbutton(page, text="开机自启", variable=self.autostart_var,
                        command=self.on_autostart).pack(anchor="w", pady=(0, 20))
        tk.Label(page, text="Token", font=FONT, fg=TEXT, bg="white").pack(anchor="w")
        row = tk.Frame(page, bg="white"); row.pack(fill="x", pady=(6, 20))
        self.token_label = tk.Label(row, text="", font=("Consolas", 11),
                                    fg=TEXT, bg=BLUE_LIGHT, padx=10, pady=5)
        self.token_label.pack(side="left")
        self._ghost(row, "复制", self.on_copy_token).pack(side="left", padx=(10, 0))
        self._ghost(row, "重新生成", self.on_regen_token).pack(side="left", padx=(8, 0))
        tk.Label(page, text="允许访问的 IP（每行一个）", font=FONT,
                 fg=TEXT, bg="white").pack(anchor="w")
        self.ips_text = tk.Text(page, height=4, font=("Consolas", 11),
                                relief="solid", bd=1)
        self.ips_text.pack(fill="x", pady=(6, 10))
        self._primary(page, "保存", self.on_save_ips).pack(anchor="e")

        # ---- 日志
        page = self._pages["logs"]
        head = tk.Frame(page, bg="white"); head.pack(fill="x", pady=(0, 12))
        tk.Label(head, text="日志", font=("Microsoft YaHei UI", 16, "bold"),
                 fg=TEXT, bg="white").pack(side="left")
        self._ghost(head, "打开目录", self.on_open_log_dir).pack(side="right")
        self._ghost(head, "刷新", self._refresh_log).pack(side="right", padx=(0, 8))
        log_frame = tk.Frame(page, bg="white")
        log_frame.pack(fill="both", expand=True)
        self.log_text = tk.Text(log_frame, font=("Consolas", 9), relief="solid",
                                bd=1, state="disabled", wrap="none",
                                bg="#f8fafc", fg=TEXT)
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # ---- 关于
        page = self._pages["about"]
        tk.Label(page, text="FastMesh1211",
                 font=("Microsoft YaHei UI", 22, "bold"), fg=TEXT,
                 bg="white").pack(anchor="w", pady=(10, 4))
        tk.Label(page, text=f"版本 {__version__}", font=FONT, fg=MUTED,
                 bg="white").pack(anchor="w")
        tk.Label(page, text="给个人 Agent 的私有内网接口。\n"
                            "Overlay VPN 组内网，FastAPI 本地执行，SSH 兜底。",
                 font=FONT, fg=TEXT, bg="white", justify="left").pack(
                     anchor="w", pady=(18, 22))
        for text, url in [("GitHub 仓库", REPO_URL), ("API 文档", API_DOC_URL)]:
            link = tk.Label(page, text=text, font=FONT, fg=BLUE, bg="white",
                            cursor="hand2")
            link.pack(anchor="w", pady=3)
            link.bind("<Button-1>", lambda _e, u=url: webbrowser.open(u))
        tk.Label(page, text="MIT License · wulaxy", font=FONT_SMALL,
                 fg=GREY, bg="white").pack(anchor="w", pady=(22, 0))

        self._show_page("home")

    # ------------------------------------------------------------- helpers
    def _refresh_settings_fields(self) -> None:
        try:
            fresh = load_settings(generate_token=False)
            settings.host, settings.port = fresh.host, fresh.port
            if fresh.token:
                settings.token = fresh.token
            settings.allowed_ips = fresh.allowed_ips
            if fresh.config_path:
                settings.config_path = fresh.config_path
        except Exception:
            pass
        self.token_label.configure(text=control.mask_token(settings.token))
        current = self.ips_text.get("1.0", "end").strip()
        wanted = "\n".join(sorted(settings.allowed_ips))
        if current != wanted and self.root.focus_get() is not self.ips_text:
            self.ips_text.delete("1.0", "end")
            self.ips_text.insert("1.0", wanted)

    def _run_async(self, fn, quiet: bool = False) -> None:
        if self.busy:
            return
        self.busy = True
        self._update_buttons()

        def worker():
            error = None
            try:
                fn()
            except Exception as exc:  # surfaced in the UI thread below
                error = exc
            self.root.after(0, lambda: self._async_done(error, quiet))

        threading.Thread(target=worker, daemon=True).start()

    def _async_done(self, error, quiet: bool) -> None:
        self.busy = False
        if error is not None and not quiet:
            messagebox.showerror("FastMesh1211", str(error))
        self._refresh_status_async()
        self._refresh_log()

    def _update_buttons(self) -> None:
        running = bool(self.status.get("running"))
        state = "disabled" if self.busy else "normal"
        self.start_btn.configure(
            state="disabled" if (self.busy or running) else state)
        self.stop_btn.configure(
            state="disabled" if (self.busy or not running) else state)
        self.restart_btn.configure(
            state="disabled" if (self.busy or not running) else state)

    # -------------------------------------------------------------- status
    def _refresh_status_async(self) -> None:
        def worker():
            status = control.service_status(settings)
            self.root.after(0, lambda: self._apply_status(status))

        threading.Thread(target=worker, daemon=True).start()

    def _status_loop(self) -> None:
        self._refresh_status_async()
        self.root.after(5000, self._status_loop)

    def _apply_status(self, status: dict) -> None:
        self.status = status
        running = status["running"]
        self.dot.configure(fg=GREEN if running else GREY)
        self.status_label.configure(
            text="运行中" if running else "已停止")
        pid = status.get("pid")
        self.info_label.configure(text=(
            f"监听 {status['host']}:{status['port']}    "
            f"版本 v{status['version']}    "
            f"运行时长 {control.format_uptime(status.get('uptime'))}"
            + (f"    PID {pid}" if pid else "")))
        self._update_buttons()

    def _refresh_log(self) -> None:
        text = control.tail_log(settings, lines=200)
        if text != self._log_cache:
            self._log_cache = text
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.insert("1.0", text)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

    def _log_loop(self) -> None:
        self._refresh_log()
        self.root.after(5000, self._log_loop)

    # ------------------------------------------------------------- actions
    def _ensure_service(self) -> None:
        if not control.probe_health(settings):
            control.start_service(settings)
            control.wait_healthy(settings, timeout=30)

    def on_start(self) -> None:
        self._run_async(self._ensure_service)

    def on_stop(self) -> None:
        self._run_async(lambda: control.stop_service(settings))

    def on_restart(self) -> None:
        def restart():
            control.stop_service(settings)
            control.start_service(settings)
            control.wait_healthy(settings, timeout=30)

        self._run_async(restart)

    def on_autostart(self) -> None:
        enabled = self.autostart_var.get()

        def apply():
            try:
                control.set_autostart(settings, enabled)
            except Exception as exc:
                message = str(exc)
                self.root.after(0, lambda: (
                    self.autostart_var.set(not enabled),
                    messagebox.showerror("开机自启", message)))

        threading.Thread(target=apply, daemon=True).start()

    def on_copy_token(self) -> None:
        if not settings.token:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(settings.token)
        self.root.update()
        self.status_label.configure(text="Token 已复制到剪贴板")
        self.root.after(2000, self._refresh_status_async)

    def on_regen_token(self) -> None:
        if not messagebox.askyesno(
                "重新生成 Token",
                "重新生成后旧 Token 立即失效（重启服务后生效），"
                "所有 Agent 侧保存的旧 Token 都需要同步更新。\n\n确定继续吗？"):
            return

        def regen():
            control.regenerate_token(settings)
            self.root.after(0, self._refresh_settings_fields)
            if self.status.get("running"):
                restart = messagebox.askyesno(
                    "重新生成 Token",
                    "新 Token 已保存。现在重启服务使其生效吗？")
                if restart:
                    self.on_restart()

        threading.Thread(target=regen, daemon=True).start()

    def on_save_ips(self) -> None:
        text = self.ips_text.get("1.0", "end")
        try:
            ips = control.validate_allowed_ips(text)
        except ValueError as exc:
            messagebox.showerror("允许 IP", str(exc))
            return
        if not ips and not messagebox.askyesno(
                "允许 IP",
                "列表为空意味着不限制来源 IP（仅靠 Token 鉴权）。"
                "确定保存吗？"):
            return
        control.save_allowed_ips(settings, ips)
        if self.status.get("running") and messagebox.askyesno(
                "允许 IP", "已保存。现在重启服务使其生效吗？"):
            self.on_restart()
        else:
            messagebox.showinfo("允许 IP", "已保存，重启服务后生效。")

    def on_open_log_dir(self) -> None:
        settings.ensure_dirs()
        if sys.platform == "win32":
            os.startfile(settings.log_dir)  # noqa: S606 - local folder
        else:
            subprocess.Popen(["xdg-open", str(settings.log_dir)])

    # -------------------------------------------------------- window / tray
    def show_window(self) -> None:
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()
        self._refresh_settings_fields()

    def on_close(self) -> None:
        if self.tray_ok:
            self.root.withdraw()
            if not self._notified_minimise:
                self._notified_minimise = True
                self.tray.notify(
                    "FastMesh1211",
                    "已最小化到托盘，后台服务继续运行。")
        else:
            self.on_exit()

    def on_exit(self) -> None:
        if self.status.get("running"):
            if not messagebox.askyesno(
                    "退出 FastMesh1211",
                    "退出将停止后台服务，Agent 将无法再操作这台电脑。\n\n"
                    "确定退出吗？"):
                return
            self.show_window()
            self._run_async(lambda: control.stop_service(settings))
            self.root.after(600, self._finish_exit)
        else:
            self._finish_exit()

    def _finish_exit(self) -> None:
        if self.busy:
            self.root.after(600, self._finish_exit)
            return
        self.tray.stop()
        self.root.destroy()

    def _show_tray_menu(self) -> None:
        menu = tk.Menu(
            self.root, tearoff=0, bg=MENU_BG, fg=MENU_FG,
            activebackground=MENU_ACTIVE_BG,
            activeforeground=MENU_ACTIVE_FG, font=FONT,
            bd=1, relief="solid")
        menu.add_command(label="打开主窗口", command=self.show_window)
        menu.add_command(
            label="停止服务" if self.status.get("running") else "启动服务",
            command=self.on_stop if self.status.get("running")
            else self.on_start)
        menu.add_separator()
        menu.add_command(label="退出", command=self.on_exit)
        x, y = self.root.winfo_pointerxy()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _poll_events(self) -> None:
        while not self.tray.events.empty():
            event = self.tray.events.get_nowait()
            if event == "menu":
                self._show_tray_menu()
            elif event == "open":
                self.show_window()
            elif event == "toggle":
                if self.status.get("running"):
                    self.on_stop()
                else:
                    self.on_start()
            elif event == "exit":
                self.show_window()
                self.on_exit()
        show_mtime = control.flag_mtime(settings, control.SHOW_FLAG)
        if show_mtime > self._show_flag_mtime:
            self._show_flag_mtime = show_mtime
            self.show_window()
        ensure_mtime = control.flag_mtime(settings, control.ENSURE_FLAG)
        if ensure_mtime > self._ensure_flag_mtime:
            self._ensure_flag_mtime = ensure_mtime
            self._run_async(self._ensure_service, quiet=True)
        self.root.after(400, self._poll_events)


def run_desktop(start_hidden: bool = False) -> int:
    if tk is None:
        logger.error("tkinter unavailable; falling back to service mode")
        from .service import run_service

        return run_service()
    settings.ensure_dirs()
    if not _acquire_gui_singleton():
        # Second launch: wake the existing shell instead of a new one.
        # --tray (scheduled-task wake) only ensures the service;
        # double-click shows the window.
        control.touch_flag(
            settings,
            control.ENSURE_FLAG if start_hidden else control.SHOW_FLAG)
        return 0
    root = tk.Tk()
    DesktopApp(root, start_hidden=start_hidden)
    root.mainloop()
    return 0

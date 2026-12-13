"""Desktop shell: pywebview panel + system tray.

The panel is HTML/CSS (WebView2 on Windows) with Lucide icons;
logic lives in control.py and is exposed to JS through PanelApi.
Closing the window minimises to the tray; the background service
is a separate process and keeps running.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

from . import __version__, control
from .config import load_settings
from .core import logger, settings
from .tray import TrayIcon

REPO_URL = "https://github.com/wulaxy/fastmesh1211"
API_DOC_URL = REPO_URL + "/blob/main/docs/API.md"

_gui_mutex = None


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


def _copy_to_clipboard(text: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        if not user32.OpenClipboard(None):
            return False
        try:
            user32.EmptyClipboard()
            data = text.encode("utf-16-le") + b"\x00\x00"
            handle = kernel32.GlobalAlloc(0x0002, len(data))
            ptr = kernel32.GlobalLock(handle)
            ctypes.memmove(ptr, data, len(data))
            kernel32.GlobalUnlock(handle)
            return bool(user32.SetClipboardData(13, handle))  # CF_UNICODETEXT
        finally:
            user32.CloseClipboard()
    except Exception:
        return False


class PanelApi:
    """JS bridge. Token never reaches JS except masked."""

    def __init__(self, app: DesktopApp):
        self._app = app
        # autostart_enabled() spawns schtasks (~30ms); the panel
        # refreshes every 5s, so cache it and invalidate on toggle.
        self._autostart_cache: tuple[float, bool] | None = None

    def _autostart(self) -> bool:
        import time

        now = time.monotonic()
        if self._autostart_cache is None \
                or now - self._autostart_cache[0] > 60:
            self._autostart_cache = (now, control.autostart_enabled())
        return self._autostart_cache[1]

    def get_state(self) -> dict:
        self._app.refresh_settings()
        # The poll thread already probes service status every 2s;
        # reuse it instead of a second HTTP probe on every panel
        # refresh.  Start/stop/restart invalidate the cache first so
        # their result is always freshly probed.
        status = self._app.fresh_status()
        if status is None:
            status = control.service_status(settings)
            self._app.set_status(status)
        return {
            "running": status["running"],
            "host": status["host"],
            "port": status["port"],
            "version": __version__,
            "service_version": status["version"],
            "uptime": control.format_uptime(status.get("uptime")),
            "uptime_seconds": status.get("uptime"),
            "pid": status.get("pid"),
            "autostart": self._autostart(),
            "overlay_glow": settings.overlay_glow,
            "overlay_badge": settings.overlay_badge,
            "takeover_pause": settings.takeover_pause,
            "resume_request": settings.resume_request,
            "token_masked": control.mask_token(settings.token),
            "allowed_ips": sorted(settings.allowed_ips),
        }

    def start_service(self) -> dict:
        result = control.start_service_detailed(settings)
        self._app.invalidate_status()
        return {**self.get_state(), "ok": result["ok"],
                "error": result.get("error")}

    def stop_service(self) -> dict:
        result = control.stop_service_detailed(settings)
        self._app.invalidate_status()
        return {**self.get_state(), "ok": result["ok"],
                "error": result.get("error")}

    def restart_service(self) -> dict:
        result = control.restart_service_detailed(settings)
        self._app.invalidate_status()
        return {**self.get_state(), "ok": result["ok"],
                "error": result.get("error")}

    def set_overlay(self, glow: bool, badge: bool,
                    takeover_pause: bool = True,
                    resume_request: bool = True) -> dict:
        settings.overlay_glow = bool(glow)
        settings.overlay_badge = bool(badge)
        settings.takeover_pause = bool(takeover_pause)
        settings.resume_request = bool(resume_request)
        control.save_config(settings, {
            "overlay_glow": bool(glow),
            "overlay_badge": bool(badge),
            "takeover_pause": bool(takeover_pause),
            "resume_request": bool(resume_request)})
        return {"ok": True}

    def set_autostart(self, enabled: bool) -> dict:
        try:
            control.set_autostart(settings, bool(enabled))
            self._autostart_cache = None
            return {"ok": True, "autostart": bool(enabled)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def copy_token(self) -> dict:
        return {"ok": bool(settings.token)
                and _copy_to_clipboard(settings.token)}

    def regen_token(self) -> dict:
        control.regenerate_token(settings)
        return {"ok": True,
                "token_masked": control.mask_token(settings.token),
                "running": bool(self._app.status.get("running"))}

    def save_host(self, host: str) -> dict:
        host = (host or "").strip()
        if not host:
            return {"ok": False, "error": "监听地址不能为空"}
        settings.host = host
        control.save_config(settings, {"host": host})
        return {"ok": True, "host": host,
                "running": bool(self._app.status.get("running"))}

    def save_ips(self, text: str) -> dict:
        try:
            ips = control.validate_allowed_ips(text or "")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        control.save_allowed_ips(settings, ips)
        return {"ok": True, "allowed_ips": ips,
                "running": bool(self._app.status.get("running"))}

    def get_listeners(self) -> dict:
        from . import adapters, events

        recent = []
        for event in events.read_recent(settings.data_dir, limit=30):
            payload = event.get("payload") or {}
            recent.append({
                "id": event.get("id"),
                "ts": event.get("ts"),
                "source": event.get("source"),
                "type": event.get("type"),
                "cwd": event.get("cwd"),
                "notification_type": payload.get("notification_type"),
            })
        return {"adapters": adapters.list_adapters(), "events": recent}

    def set_listener(self, adapter_id: str, enabled: bool) -> dict:
        from . import adapters

        try:
            result = adapters.set_adapter(adapter_id, bool(enabled))
        except KeyError:
            return {"ok": False, "error": f"未知适配器：{adapter_id}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {**result, **self.get_listeners()}

    def get_log(self) -> str:
        return control.tail_log(settings, lines=500)

    def open_log_dir(self) -> dict:
        settings.ensure_dirs()
        if sys.platform == "win32":
            os.startfile(settings.log_dir)  # noqa: S606 - local folder
        else:
            subprocess.Popen(["xdg-open", str(settings.log_dir)])
        return {"ok": True}

    def export_agentkit(self, include_config: bool = False) -> dict:
        """Write FastMesh-AgentKit.zip to the Desktop for drag-and-drop
        into another agent. No token/IP inside; user supplies those."""
        import zipfile
        roots = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
        roots.append(Path(__file__).resolve().parents[2])
        files = {
            "README-接入说明.md": "agentkit/README.md",
            "SKILL.md": "SKILL.md",
            "docs/AGENT.md": "docs/AGENT.md",
            "docs/API.md": "docs/API.md",
            "mcp_server.py": "src/fastmesh1211/mcp_server.py",
            "client.py": "src/fastmesh1211/client.py",
        }
        desktop = Path.home() / "Desktop"
        out = desktop / "FastMesh-AgentKit.zip"
        try:
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                for arc, rel in files.items():
                    for root in roots:
                        src = root / rel
                        if src.is_file():
                            z.write(src, f"FastMesh-AgentKit/{arc}")
                            break
                if include_config:
                    self._app.refresh_settings()
                    cfg = {
                        "FASTMESH1211_URL":
                            f"http://{settings.host}:{settings.port}",
                        "FASTMESH1211_TOKEN": settings.token,
                    }
                    z.writestr(
                        "FastMesh-AgentKit/connection.json",
                        __import__("json").dumps(cfg, indent=2))
                    z.writestr(
                        "FastMesh-AgentKit/.env",
                        "\n".join(f"{k}={v}" for k, v in cfg.items()) + "\n")
                for root in roots:
                    ex = root / "examples"
                    if ex.is_dir():
                        for f in sorted(ex.iterdir()):
                            if f.is_file():
                                z.write(f, f"FastMesh-AgentKit/examples/{f.name}")
                        break
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": str(out)}

    def open_url(self, which: str) -> dict:
        url = {"repo": REPO_URL, "docs": API_DOC_URL}.get(which)
        if url:
            webbrowser.open(url)
        return {"ok": bool(url)}

    def exit_app(self) -> dict:
        threading.Thread(target=self._app.exit_now, daemon=True).start()
        return {"ok": True}


class DesktopApp:
    def __init__(self, start_hidden: bool = False):
        self.status: dict = {"running": False}
        self._status_at = 0.0
        self._window_visible = not start_hidden
        self.exiting = False
        self._notified = False
        self._show_mtime = control.flag_mtime(settings, control.SHOW_FLAG)
        self._ensure_mtime = control.flag_mtime(settings, control.ENSURE_FLAG)
        self.window = None
        icon = control.icon_path()
        self.tray = TrayIcon(
            icon, "FastMesh",
            is_running=lambda: self.status.get("running"),
            is_locked=self._agent_locked)
        self.tray_ok = self.tray.start()
        self.start_hidden = start_hidden
        self._config_mtime: float | None = None
        self._titlebar_styled = False
        self._icon_handles: dict[int, int] = {}

    def set_status(self, status: dict) -> None:
        import time

        self.status = status
        self._status_at = time.monotonic()

    def fresh_status(self, max_age: float = 1.5) -> dict | None:
        import time

        if self._status_at and \
                time.monotonic() - self._status_at < max_age:
            return self.status
        return None

    def invalidate_status(self) -> None:
        self._status_at = 0.0

    def refresh_settings(self) -> None:
        # Called on every panel refresh; only re-read the config
        # file when it actually changed on disk.
        try:
            from .config import find_config_path

            path = find_config_path()
            mtime = path.stat().st_mtime if path else 0.0
            if mtime == self._config_mtime:
                return
            self._config_mtime = mtime
            fresh = load_settings(generate_token=False)
            settings.host, settings.port = fresh.host, fresh.port
            if fresh.token:
                settings.token = fresh.token
            settings.allowed_ips = fresh.allowed_ips
            settings.overlay_glow = fresh.overlay_glow
            settings.overlay_badge = fresh.overlay_badge
            settings.takeover_pause = fresh.takeover_pause
            settings.resume_request = fresh.resume_request
            if fresh.config_path:
                settings.config_path = fresh.config_path
        except Exception:
            pass

    def _agent_locked(self) -> bool:
        """Tray resume fallback visibility: service alive and its
        control-state heartbeat says the user-takeover lock is on."""
        if not self.status.get("running"):
            return False
        state = control.read_control_state(settings)
        import time

        fresh = time.time() - float(state.get("updated_at") or 0) < 10
        return bool(fresh and state.get("locked"))

    def ensure_service(self) -> None:
        if not control.probe_health(settings):
            control.start_service(settings)
            control.wait_healthy(settings, timeout=30)

    def show_window(self) -> None:
        self._window_visible = True
        if self.window:
            self.window.show()
            self.window.restore()

    def on_closing(self) -> bool:
        if self.exiting or not self.tray_ok:
            return True
        self.window.hide()
        self._window_visible = False
        if not self._notified:
            self._notified = True
            self.tray.notify("FastMesh", "已最小化到托盘，后台服务继续运行。")
        return False

    def exit_now(self) -> None:
        self.exiting = True
        try:
            if control.probe_health(settings):
                control.stop_service(settings)
        finally:
            self.tray.stop()
            if self.window:
                self.window.destroy()

    def _poll(self) -> None:
        import time

        # Two cadences: tray clicks and wake-up flags must feel
        # instant (a 2s sleep here made tray-open and double-click
        # wake-up lag by up to 2s), while the HTTP status probe only
        # needs to run every couple of seconds.
        last_status = 0.0
        while not self.exiting:
            try:
                while not self.tray.events.empty():
                    event = self.tray.events.get_nowait()
                    if event == "open":
                        self.show_window()
                    elif event == "toggle":
                        if self.status.get("running"):
                            control.stop_service(settings)
                        else:
                            self.ensure_service()
                        self.set_status(
                            control.service_status(settings))
                        last_status = time.monotonic()
                    elif event == "resume":
                        control.touch_flag(settings, control.RESUME_FLAG)
                    elif event == "exit":
                        self.show_window()
                        if self.window:
                            self.window.evaluate_js("showExit()")
                show = control.flag_mtime(settings, control.SHOW_FLAG)
                if show > self._show_mtime:
                    self._show_mtime = show
                    self.show_window()
                ensure = control.flag_mtime(settings, control.ENSURE_FLAG)
                if ensure > self._ensure_mtime:
                    self._ensure_mtime = ensure
                    self.ensure_service()
                now = time.monotonic()
                # Hidden in tray: 5s cadence is plenty for the tray
                # menu state; visible panel keeps 2s freshness.
                cadence = 2.0 if self._window_visible else 5.0
                if now - last_status >= cadence:
                    last_status = now
                    self.set_status(control.service_status(settings))
                    self._style_titlebar()
            except Exception:
                logger.exception("desktop poll failed")
            time.sleep(0.15)

    def _style_titlebar(self) -> None:
        """Light caption bar matching the panel (Win11 DWM).

        Runs until the window exists, then never again: re-setting
        the icon every poll leaked GDI handles and could flicker
        the taskbar button."""
        if sys.platform != "win32" or self._titlebar_styled:
            return
        try:
            hwnd = ctypes.windll.user32.FindWindowW(None, "FastMesh")
            if not hwnd:
                return
            # Taskbar/title icon: replace the pythonw default.
            # WM_SETICON alone does not move the taskbar button off the
            # host exe icon; the class icon must be replaced too.
            icon = control.icon_path()
            if icon:
                user32 = ctypes.windll.user32
                for size, kind in ((32, 1), (16, 0)):
                    handle = self._icon_handles.get(size)
                    if not handle:
                        handle = user32.LoadImageW(
                            None, str(icon), 1, size, size, 0x10)
                        if handle:
                            self._icon_handles[size] = handle
                    if handle:
                        user32.SendMessageW(hwnd, 0x0080, kind, handle)
                        # GCLP_HICON=-14, GCLP_HICONSM=-34
                        user32.SetClassLongPtrW(
                            hwnd, -14 if kind else -34, handle)
            dwm = ctypes.windll.dwmapi
            # COLORREF is 0x00BBGGRR: caption #f8fafc, text #0f172a
            for attr, value in ((35, 0x00FCFAF8), (36, 0x002A170F),
                                (34, 0x00F0E8E2)):
                color = ctypes.c_int(value)
                dwm.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(color), ctypes.sizeof(color))
            self._titlebar_styled = True
        except Exception:
            pass

    def run(self) -> int:
        import webview

        self.window = webview.create_window(
            "FastMesh", html=PANEL_HTML, js_api=PanelApi(self),
            width=860, height=600, min_size=(720, 500),
            hidden=self.start_hidden, background_color="#f8fafc")
        self.window.events.closing += self.on_closing
        threading.Thread(target=self._poll, daemon=True).start()
        threading.Thread(target=self.ensure_service, daemon=True).start()
        icon = control.icon_path()
        try:
            webview.start(icon=str(icon) if icon else None)
        except TypeError:
            webview.start()
        return 0


def run_desktop(start_hidden: bool = False) -> int:
    if sys.platform == "win32":
        try:
            # Own taskbar identity instead of grouping under pythonw.exe.
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "wulaxy.FastMesh")
        except Exception:
            pass
    settings.ensure_dirs()
    if not _acquire_gui_singleton():
        control.touch_flag(
            settings,
            control.ENSURE_FLAG if start_hidden else control.SHOW_FLAG)
        return 0
    try:
        import webview  # noqa: F401
    except Exception:
        logger.error("pywebview unavailable; falling back to service mode")
        from .service import run_service

        return run_service()
    return DesktopApp(start_hidden=start_hidden).run()


# Lucide icons (ISC; some derived from Feather, MIT) — see
# THIRD_PARTY_NOTICES.md. Inline SVG, stroke=currentColor.
def _icon(paths: str) -> str:
    return (f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            f'stroke-width="2" stroke-linecap="round" '
            f'stroke-linejoin="round">{paths}</svg>')


_ICONS = {
    "dashboard": _icon('<rect x="3" y="3" width="7" height="9" rx="1"/>'
                       '<rect x="14" y="3" width="7" height="5" rx="1"/>'
                       '<rect x="14" y="12" width="7" height="9" rx="1"/>'
                       '<rect x="3" y="16" width="7" height="5" rx="1"/>'),
    "settings": _icon('<line x1="4" y1="21" x2="4" y2="14"/>'
                      '<line x1="4" y1="10" x2="4" y2="3"/>'
                      '<line x1="12" y1="21" x2="12" y2="12"/>'
                      '<line x1="12" y1="8" x2="12" y2="3"/>'
                      '<line x1="20" y1="21" x2="20" y2="16"/>'
                      '<line x1="20" y1="12" x2="20" y2="3"/>'
                      '<line x1="2" y1="14" x2="6" y2="14"/>'
                      '<line x1="10" y1="8" x2="14" y2="8"/>'
                      '<line x1="18" y1="16" x2="22" y2="16"/>'),
    "logs": _icon('<path d="M15 12h-5"/><path d="M15 8h-5"/>'
                  '<path d="M19 17V5a2 2 0 0 0-2-2H4"/>'
                  '<path d="M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1'
                  'a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3"/>'),
    "info": _icon('<circle cx="12" cy="12" r="10"/>'
                  '<path d="M12 16v-4"/><path d="M12 8h.01"/>'),
    "play": _icon('<polygon points="6 3 20 12 6 21 6 3"/>'),
    "stop": _icon('<rect x="5" y="5" width="14" height="14" rx="2"/>'),
    "restart": _icon('<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>'
                     '<path d="M3 3v5h5"/>'),
    "copy": _icon('<rect x="9" y="9" width="13" height="13" rx="2"/>'
                  '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>'),
    "refresh": _icon('<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/>'
                     '<path d="M21 3v5h-5"/>'
                     '<path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/>'
                     '<path d="M8 16H3v5"/>'),
    "folder": _icon('<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5'
                    'l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9'
                    'a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H20a2 2 0 0 1 2 2v2"/>'),
    "power": _icon('<path d="M12 2v10"/>'
                   '<path d="M18.4 6.6a9 9 0 1 1-12.77.04"/>'),
    "external": _icon('<path d="M15 3h6v6"/><path d="M10 14 21 3"/>'
                      '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'),
    "key": _icon('<circle cx="7.5" cy="15.5" r="5.5"/>'
                 '<path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/>'),
    "shield": _icon('<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01'
                    'C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72'
                    'a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>'),
    "bell": _icon('<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/>'
                  '<path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>'),
}

PANEL_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>FastMesh</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"Microsoft YaHei UI",system-ui,sans-serif;background:#f8fafc;
 color:#0f172a;display:flex;height:100vh;overflow:hidden;font-size:14px}
aside{width:200px;background:#fff;border-right:1px solid #e2e8f0;
 display:flex;flex-direction:column;padding:20px 12px;flex-shrink:0}
.logo{font-size:18px;font-weight:700;padding:0 10px}
.ver{color:#64748b;font-size:12px;padding:2px 10px 18px}
nav{display:flex;flex-direction:column;gap:4px}
nav button{display:flex;align-items:center;gap:10px;padding:9px 12px;border:0;
 border-radius:9px;background:transparent;color:#334155;font:inherit;
 cursor:pointer;text-align:left}
nav button svg{width:18px;height:18px;flex-shrink:0}
nav button:hover{background:#f1f5f9}
nav button.active{background:#eff6ff;color:#2563eb;font-weight:600}
.exit{margin-top:auto;display:flex;align-items:center;gap:10px;padding:9px 12px;
 border:0;border-radius:9px;background:transparent;color:#64748b;font:inherit;
 cursor:pointer;text-align:left}
.exit svg{width:18px;height:18px}
.exit:hover{background:#fef2f2;color:#dc2626}
main{flex:1;padding:28px 32px;overflow-y:auto}
.page{display:none}.page.active{display:block}
h1{font-size:20px;margin-bottom:20px}
.card{background:#fff;border:1px solid #e6edf5;border-radius:16px;
 box-shadow:0 1px 2px rgba(15,23,42,.04),0 8px 24px -16px rgba(37,99,235,.18);
 padding:24px;margin-bottom:16px}
.status{display:flex;align-items:center;gap:12px}
.dot{width:11px;height:11px;border-radius:50%;background:#cbd5e1;flex-shrink:0;
 transition:background .25s,box-shadow .25s}
.dot.on{background:#22c55e;box-shadow:0 0 0 5px #dcfce7}
.dot.busy{background:#f59e0b;box-shadow:0 0 0 5px #fef3c7;
 animation:pulse 1s ease-in-out infinite}
@keyframes pulse{50%{box-shadow:0 0 0 8px rgba(245,158,11,.12)}}
.status b{font-size:22px;font-weight:650;letter-spacing:.01em}
.pid{margin-left:auto;color:#94a3b8;font-size:12px;background:#f8fafc;
 border:1px solid #eef2f7;border-radius:999px;padding:3px 10px;
 font-variant-numeric:tabular-nums}
.metrics{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:22px}
.metric{background:linear-gradient(180deg,#fbfdff,#f6f9fd);
 border:1px solid #e6edf5;border-radius:12px;padding:14px 16px;min-width:0}
.metric span{display:block;color:#8494a7;font-size:12px;letter-spacing:.06em;
 margin-bottom:6px}
.metric strong{font-size:16px;font-weight:600;white-space:nowrap;
 font-variant-numeric:tabular-nums}
.metric strong.mono{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;
 font-size:14.5px;font-weight:550}
.btns{display:flex;gap:10px;margin-top:22px}
button.btn{display:inline-flex;align-items:center;gap:7px;padding:10px 20px;
 border-radius:10px;border:1px solid #dbe4ef;background:#fff;color:#1e293b;
 font:inherit;font-weight:550;cursor:pointer;
 transition:background .15s,border-color .15s,box-shadow .15s,transform .05s}
button.btn svg{width:16px;height:16px}
button.btn:hover:not(:disabled){background:#f4f8fd;border-color:#c3d5ec;
 box-shadow:0 2px 8px -4px rgba(37,99,235,.35)}
button.btn:active:not(:disabled){transform:scale(.98)}
button.btn:focus-visible{outline:none;border-color:#2563eb;
 box-shadow:0 0 0 3px #dbeafe}
button.btn.primary{background:linear-gradient(180deg,#2f6df0,#2563eb);
 border-color:#2563eb;color:#fff;
 box-shadow:0 4px 14px -6px rgba(37,99,235,.6)}
button.btn.primary:hover:not(:disabled){background:linear-gradient(180deg,#2a63dd,#1d4ed8);
 border-color:#1d4ed8}
button.btn.danger:hover:not(:disabled){background:#fef2f2;border-color:#fecaca;
 color:#dc2626;box-shadow:0 2px 8px -4px rgba(220,38,38,.3)}
button.btn:disabled{opacity:.45;cursor:default;box-shadow:none}
button.btn .spinner{display:none;width:15px;height:15px;border-radius:50%;
 border:2px solid rgba(37,99,235,.25);border-top-color:#2563eb;
 animation:spin .7s linear infinite}
button.btn.primary .spinner{border-color:rgba(255,255,255,.35);
 border-top-color:#fff}
button.btn.loading .spinner{display:block}
button.btn.loading svg{display:none}
@keyframes spin{to{transform:rotate(360deg)}}
.hint{color:#a3b1c2;font-size:12px;margin-top:16px}
.row{display:flex;align-items:center;justify-content:space-between;gap:16px}
.row+.row{margin-top:20px;padding-top:20px;border-top:1px solid #f1f5f9}
.label{font-weight:600;display:flex;align-items:center;gap:8px}
.label svg{width:17px;height:17px;color:#2563eb}
.sub{color:#64748b;font-size:12px;margin-top:3px}
.switch{position:relative;width:46px;height:26px;flex-shrink:0;cursor:pointer}
.switch input{display:none}
.switch i{position:absolute;inset:0;background:#cbd5e1;border-radius:999px;
 transition:.15s}
.switch i:before{content:"";position:absolute;width:20px;height:20px;left:3px;
 top:3px;background:#fff;border-radius:50%;transition:.15s;
 box-shadow:0 1px 3px rgba(0,0,0,.2)}
.switch input:checked+i{background:#2563eb}
.switch input:checked+i:before{transform:translateX(20px)}
.token{font-family:Consolas,monospace;background:#f1f5f9;border:1px solid #e2e8f0;
 border-radius:8px;padding:8px 14px;color:#0f172a}
textarea{width:100%;height:96px;border:1px solid #e2e8f0;border-radius:10px;
 padding:10px 12px;font-family:Consolas,monospace;font-size:13px;color:#0f172a;
 background:#fff;resize:vertical;outline:none}
textarea:focus{border-color:#2563eb;box-shadow:0 0 0 3px #dbeafe}
.logbar{display:flex;gap:8px;align-items:center;margin-bottom:12px;flex-wrap:wrap}
.logbar input,.logbar select{border:1px solid #e2e8f0;border-radius:9px;
 padding:8px 12px;font-size:13px;color:#0f172a;background:#fff;outline:none}
.logbar input{flex:1;min-width:160px}
.logbar input:focus,.logbar select:focus{border-color:#2563eb;
 box-shadow:0 0 0 3px #dbeafe}
.logcount{color:#64748b;font-size:12px}
div.log{background:#0f172a;border-radius:12px;padding:12px 16px;
 font-family:Consolas,monospace;font-size:12px;line-height:1.7;height:380px;
 overflow:auto;color:#cbd5e1}
div.log .ln{white-space:pre-wrap;word-break:break-all;padding:1px 6px;
 border-radius:4px}
div.log .ln:hover{background:#1e293b}
div.log .lv-ERROR,div.log .lv-CRITICAL{color:#fca5a5}
div.log .lv-WARNING{color:#fcd34d}
div.log .lv-DEBUG{color:#64748b}
div.log .empty{color:#64748b;padding:8px 6px}
.badge{font-size:11px;color:#2563eb;background:#eff6ff;border-radius:999px;
 padding:2px 9px;font-weight:600}
.badge.off{color:#94a3b8;background:#f1f5f9}
.ev{display:flex;gap:12px;align-items:baseline;padding:9px 2px;
 border-top:1px solid #f1f5f9;font-size:13px}
.ev:first-child{border-top:0}
.ev time{color:#94a3b8;font-size:12px;white-space:nowrap;
 font-variant-numeric:tabular-nums}
.ev .etype{font-weight:600;color:#1e293b;white-space:nowrap}
.ev .ecwd{color:#64748b;overflow:hidden;text-overflow:ellipsis;
 white-space:nowrap}
.ev-empty{color:#94a3b8;font-size:13px;padding:6px 2px}
.about-name{font-size:28px;font-weight:700}
.link{display:flex;align-items:center;gap:8px;color:#2563eb;cursor:pointer;
 padding:6px 0;width:fit-content}
.link svg{width:15px;height:15px}
.link:hover{text-decoration:underline}
#toast{position:fixed;bottom:24px;left:50%;
 transform:translateX(-50%) translateY(6px);
 background:#0f172a;color:#fff;padding:11px 20px;border-radius:11px;
 box-shadow:0 10px 30px -8px rgba(15,23,42,.45);
 opacity:0;pointer-events:none;transition:.22s;font-size:13px;z-index:50;
 max-width:80vw;text-align:center}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
#toast.error{background:#b91c1c}
#modal{position:fixed;inset:0;background:rgba(15,23,42,.45);display:none;
 align-items:center;justify-content:center}
#modal.show{display:flex}
.dialog{background:#fff;border-radius:14px;padding:24px;width:360px;
 box-shadow:0 12px 40px rgba(15,23,42,.25)}
.dialog h2{font-size:16px;margin-bottom:10px}
.dialog p{color:#475569;line-height:1.6;margin-bottom:20px}
.dialog .btns{justify-content:flex-end;margin-top:0}
</style></head><body>
<aside>
 <div class="logo">FastMesh</div><div class="ver" id="ver">v—</div>
 <nav>
  <button data-page="home" class="active">__ICON_dashboard__概览</button>
  <button data-page="listeners">__ICON_bell__监听</button>
  <button data-page="settings">__ICON_settings__设置</button>
  <button data-page="logs">__ICON_logs__日志</button>
  <button data-page="agent">__ICON_key__接入</button>
  <button data-page="about">__ICON_info__关于</button>
 </nav>
 <button class="exit" onclick="showExit()">__ICON_power__退出程序</button>
</aside>
<main>
 <section class="page active" id="page-home">
  <div class="card">
   <div class="status"><span class="dot" id="dot"></span><b id="status">检测中…</b>
    <span class="pid" id="m-pid" hidden></span></div>
   <div class="metrics">
    <div class="metric"><span>监听</span><strong class="mono" id="m-listen">—</strong></div>
    <div class="metric"><span>版本</span><strong id="m-version">—</strong></div>
    <div class="metric"><span>运行时长</span><strong id="m-uptime">—</strong></div>
   </div>
   <div class="btns">
    <button class="btn primary" id="btn-start" onclick="act('start_service')">__ICON_play__<span>启动</span><span class="spinner"></span></button>
    <button class="btn danger" id="btn-stop" onclick="act('stop_service')">__ICON_stop__<span>停止</span><span class="spinner"></span></button>
    <button class="btn" id="btn-restart" onclick="act('restart_service')">__ICON_restart__<span>重启</span><span class="spinner"></span></button>
   </div>
  </div>
  <p class="hint">关闭窗口后在托盘继续运行</p>
 </section>
 <section class="page" id="page-listeners">
  <h1>监听</h1>
  <div class="card" id="adapter-list"><div class="ev-empty">加载中…</div></div>
  <div class="card">
   <div class="row" style="margin:0;padding:0;border:0">
    <div class="label">最近事件</div>
    <button class="btn" onclick="loadListeners()">__ICON_refresh__刷新</button>
   </div>
   <div id="event-list" style="margin-top:10px">
    <div class="ev-empty">暂无事件</div></div>
  </div>
  <p class="hint">开启后，软件完成任务或等待确认时主动通知 Agent，不用盯着屏幕。各软件的注意事项写在它名字下面。</p>
 </section>
 <section class="page" id="page-settings">
  <h1>设置</h1>
  <div class="card">
   <div class="row"><div><div class="label">开机自启</div>
    <div class="sub">登录后进入托盘并启动服务</div></div>
    <label class="switch"><input type="checkbox" id="autostart"
     onchange="setAutostart(this)"><i></i></label></div>
   <div class="row"><div><div class="label">控制光晕</div>
    <div class="sub">Agent 接管鼠标键盘时气泡周围闪蓝光；你接管时变琥珀色</div></div>
    <label class="switch"><input type="checkbox" id="ov-glow"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div><div class="label">控制标识</div>
    <div class="sub">顶部气泡一直显示 Agent 状态（等待操作/操作类型）</div></div>
    <label class="switch"><input type="checkbox" id="ov-badge"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div><div class="label">用户接管暂停</div>
    <div class="sub">你抢鼠标键盘时暂停 Agent，点顶部气泡或托盘菜单继续</div></div>
    <label class="switch"><input type="checkbox" id="ov-takeover"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div><div class="label">允许 Agent 申请恢复</div>
    <div class="sub">暂停时 Agent 可弹窗申请继续，你点允许才恢复（远程桌面看不见气泡时用）</div></div>
    <label class="switch"><input type="checkbox" id="ov-resume-req"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div><div class="label">__ICON_key__Token</div>
    <div class="sub">重新生成后旧 Token 失效</div></div>
    <div style="display:flex;gap:8px;align-items:center">
     <span class="token" id="token">—</span>
     <button class="btn" onclick="copyToken()">__ICON_copy__复制</button>
     <button class="btn" onclick="askRegen()">重新生成</button></div></div>
  </div>
  <div class="card">
   <div class="label" style="margin-bottom:12px">监听地址</div>
   <div style="display:flex;gap:8px">
    <input id="host" spellcheck="false" placeholder="127.0.0.1 或 Tailscale 地址 100.x.x.x"
     style="flex:1;padding:8px 10px;border:1px solid var(--border);border-radius:8px;font:inherit">
    <button class="btn primary" onclick="saveHost()">保存</button></div>
   <p class="hint">Agent 在另一台机器上时，填这台电脑的内网地址。不要填 0.0.0.0。</p>
  </div>
  <div class="card">
   <div class="label" style="margin-bottom:12px">__ICON_shield__允许访问的 IP</div>
   <textarea id="ips" spellcheck="false"></textarea>
   <div class="btns" style="justify-content:flex-end">
    <button class="btn primary" onclick="saveIps()">保存</button></div>
  </div>
 </section>
 <section class="page" id="page-logs">
  <h1>日志</h1>
  <div class="logbar">
   <input id="log-q" placeholder="搜索关键字…" oninput="renderLog()">
   <select id="log-level" onchange="renderLog()">
    <option value="">全部级别</option>
    <option value="INFO">信息</option>
    <option value="WARNING">警告</option>
    <option value="ERROR">错误</option>
   </select>
   <span class="logcount" id="log-count"></span>
  </div>
  <div class="log" id="log"><div class="empty">加载中…</div></div>
  <div class="btns">
   <button class="btn" onclick="loadLog()">__ICON_refresh__刷新</button>
   <button class="btn" onclick="api.open_log_dir()">__ICON_folder__打开目录</button>
  </div>
 </section>
 <section class="page" id="page-agent">
  <h1>Agent 接入</h1>
  <div class="card">
   <div class="label">生成接入压缩包</div>
   <p class="sub" style="line-height:1.8;margin:8px 0 14px">
    把 Skills、MCP 适配器、接入文档打包成
    <b>FastMesh-AgentKit.zip</b>。导出到桌面后，拖给其他 Agent，
    它读完即可学会连接并操作这台电脑。</p>
   <label style="display:flex;gap:8px;align-items:center;margin-bottom:16px;
    font-size:13px;color:#334155;cursor:pointer">
    <input type="checkbox" id="kit-config" checked>
    包含连接配置（当前地址 + Token），一键拖过去即可连通</label>
   <button class="btn primary" onclick="exportKit()">__ICON_folder__生成并导出到桌面</button>
   <p class="hint" style="margin-top:14px;line-height:1.7">
    含 Token 的压缩包等同于本机控制权，只拖给自己的 Agent。<br>
    Token 重置或 IP 变化后，重新生成一次即可，包内配置会自动更新。</p>
  </div>
 </section>
 <section class="page" id="page-about">
  <div class="card">
   <div class="about-name">FastMesh</div>
   <p class="sub" id="about-ver" style="font-size:13px;margin:6px 0 16px">版本 —</p>
   <p style="line-height:1.8;color:#334155">FastMesh 为个人 AI Agent 提供安全、私有的
   本机执行接口。Agent 通过加密内网隧道访问本机服务，可执行命令、管理文件、
   操作图形界面，无需将任何端口暴露到公网。</p>
   <div style="margin-top:16px;line-height:1.9;color:#334155;font-size:13px">
    <div><b>组网层</b>　Overlay VPN 建立点对点加密内网，服务仅监听内网地址</div>
    <div><b>执行层</b>　FastAPI 结构化接口：命令、文件、截图与 GUI 操作</div>
    <div><b>兜底层</b>　SSH 保留为服务不可用时的恢复通道</div>
    <div><b>安全</b>　Token 鉴权、来源 IP 白名单、审计日志与敏感参数脱敏</div>
   </div>
   <div style="margin-top:18px">
    <a class="link" onclick="api.open_url('repo')">GitHub 仓库__ICON_external__</a>
    <a class="link" onclick="api.open_url('docs')">API 文档__ICON_external__</a>
   </div>
   <p class="hint" style="margin-top:22px">开源软件 · MIT License · © wulaxy</p>
  </div>
 </section>
</main>
<div id="toast"></div>
<div id="modal"><div class="dialog"><h2 id="m-title"></h2><p id="m-text"></p>
 <div class="btns"><button class="btn" onclick="closeModal()">取消</button>
 <button class="btn primary" id="m-ok">确定</button></div></div></div>
<script>
const api = () => window.pywebview.api;
let busy=false, modalCb=null, upBase=null, upAt=0, isRunning=false, logLines=[];
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('nav button').forEach(x=>x.classList.remove('active'));
 b.classList.add('active');
 document.querySelectorAll('.page').forEach(p=>p.classList.remove('active'));
 document.getElementById('page-'+b.dataset.page).classList.add('active');
 if(b.dataset.page==='logs')loadLog();
 if(b.dataset.page==='listeners')loadListeners();
});
const EV_LABEL={'trae.task_stop':'Trae 任务完成','trae.notification':'Trae 通知','claude.task_stop':'Claude 任务完成','claude.notification':'Claude 通知','codex.task_stop':'Codex 任务完成','cursor.task_stop':'Cursor 任务完成','workbuddy.task_stop':'WorkBuddy 任务完成','workbuddy.notification':'WorkBuddy 通知','minimax.task_stop':'MiniMax 任务完成','minimax.notification':'MiniMax 等待批准','opencode.session_idle':'OpenCode 任务完成','opencode.session_error':'OpenCode 会话出错'};
function esc(t){const d=document.createElement('div');
 d.textContent=t==null?'':String(t);return d.innerHTML;}
function renderListeners(r){
 const list=document.getElementById('adapter-list');
 list.innerHTML=r.adapters.map(a=>
  '<div class="row"><div><div class="label">'+esc(a.name)+
  ' <span class="badge'+(a.detected?'':' off')+'">'+
  (a.supported===false?'暂不支持':(a.detected?'已检测到':'未检测到'))+'</span></div>'+
  '<div class="sub">'+esc(a.description)+'</div>'+
  (a.note?'<div class="sub">'+esc(a.note)+'</div>':'')+'</div>'+
  '<label class="switch"><input type="checkbox" data-adapter="'+
  esc(a.id)+'" '+(a.enabled?'checked':'')+
  ((a.detected&&a.supported!==false&&!(a.conflict&&!a.enabled))?'':' disabled')+
  ' onchange="setListener(this)"><i></i></label></div>').join('')
  ||'<div class="ev-empty">暂无适配器</div>';
 const ev=document.getElementById('event-list');
 ev.innerHTML=r.events.length?r.events.map(e=>{
  const t=e.ts?new Date(e.ts*1000).toLocaleString('zh-CN',
   {month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',
    second:'2-digit',hour12:false}):'';
  const label=EV_LABEL[e.type]||e.type;
  const extra=e.notification_type?' · '+e.notification_type:'';
  return '<div class="ev"><time>'+esc(t)+'</time>'+
   '<span class="etype">'+esc(label)+esc(extra)+'</span>'+
   '<span class="ecwd">'+esc(e.cwd||'')+'</span></div>';
 }).join(''):'<div class="ev-empty">暂无事件</div>';
}
async function loadListeners(){
 try{renderListeners(await api().get_listeners());}catch(e){}}
async function setListener(el){
 const r=await api().set_listener(el.dataset.adapter,el.checked);
 if(r&&r.ok){renderListeners(r);
  toast(el.checked?'监听已开启':'监听已关闭');}
 else{el.checked=!el.checked;
  toast('操作失败'+(r&&r.error?'：'+r.error:''),true);}}
let toastTimer=null;
function toast(t,isError){const e=document.getElementById('toast');
 e.textContent=t;e.className='show'+(isError?' error':'');
 clearTimeout(toastTimer);
 toastTimer=setTimeout(()=>{e.className='';},isError?4200:2200);}
function ask(title,text,cb){document.getElementById('m-title').textContent=title;
 document.getElementById('m-text').textContent=text;modalCb=cb;
 document.getElementById('modal').classList.add('show');}
function closeModal(){document.getElementById('modal').classList.remove('show');}
document.getElementById('m-ok').onclick=()=>{closeModal();if(modalCb)modalCb();};
function showExit(){ask('退出 FastMesh','退出将停止后台服务，Agent 将无法再操作这台电脑。',
 ()=>api().exit_app());}
function setText(id,t){const e=document.getElementById(id);
 if(e.textContent!==t)e.textContent=t;}
function setChecked(id,v){const e=document.getElementById(id);
 if(e.checked!==!!v)e.checked=!!v;}
function apply(s){
 setText('ver','v'+s.version);
 setText('about-ver','版本 '+s.version);
 if(!busy){
  const dot=document.getElementById('dot');
  const cls='dot'+(s.running?' on':'');
  if(dot.className!==cls)dot.className=cls;
  setText('status',s.running?'运行中':'已停止');
 }
 const pid=document.getElementById('m-pid');
 pid.hidden=!(s.running&&s.pid);
 if(s.pid)setText('m-pid','PID '+s.pid);
 setText('m-listen',s.host+':'+s.port);
 setText('m-version','v'+s.service_version);
 isRunning=s.running;
 upBase=(s.running&&s.uptime_seconds!=null)?s.uptime_seconds:null;
 upAt=Date.now();tickUptime();
 document.getElementById('btn-start').disabled=busy||s.running;
 document.getElementById('btn-stop').disabled=busy||!s.running;
 document.getElementById('btn-restart').disabled=busy||!s.running;
 setChecked('autostart',s.autostart);
 setChecked('ov-glow',s.overlay_glow);
 const host=document.getElementById('host');
 if(document.activeElement!==host&&host.value!==s.host)
  host.value=s.host;
 setChecked('ov-badge',s.overlay_badge);
 setChecked('ov-takeover',s.takeover_pause);
 setChecked('ov-resume-req',s.resume_request);
 setText('token',s.token_masked);
 const ips=document.getElementById('ips');
 const ipsText=s.allowed_ips.join('\n');
 if(document.activeElement!==ips&&ips.value!==ipsText)
  ips.value=ipsText;
}
async function refresh(){if(busy||document.hidden)return;
 try{apply(await api().get_state());}catch(e){}}
const ACT_UI={start_service:['btn-start','正在启动…','已启动'],
 stop_service:['btn-stop','正在停止…','已停止'],
 restart_service:['btn-restart','正在重启…','已重启']};
async function act(name){if(busy)return;
 const [btnId,doing,done]=ACT_UI[name]||[null,'处理中…','完成'];
 busy=true;
 // Synchronous busy state: buttons lock and status changes on the
 // click itself, before any bridge round-trip or refresh tick.
 ['btn-start','btn-stop','btn-restart'].forEach(id=>{
  const b=document.getElementById(id);
  b.disabled=true;b.classList.toggle('loading',id===btnId);});
 document.getElementById('dot').className='dot busy';
 document.getElementById('status').textContent=doing;
 let r=null;
 try{r=await api()[name]();}catch(e){r={ok:false,error:String(e)};}
 busy=false;
 document.querySelectorAll('.btn.loading').forEach(
  b=>b.classList.remove('loading'));
 if(r&&r.running!==undefined)apply(r);else refresh();
 if(r&&r.ok)toast(done);
 else toast('操作失败'+(r&&r.error?'：'+r.error:''),true);
 refresh();}
async function setOverlay(){await api().set_overlay(
 document.getElementById('ov-glow').checked,
 document.getElementById('ov-badge').checked,
 document.getElementById('ov-takeover').checked,
 document.getElementById('ov-resume-req').checked);toast('已保存');}
async function setAutostart(el){const r=await api().set_autostart(el.checked);
 if(!r.ok){el.checked=!el.checked;toast(r.error||'设置失败');}}
async function copyToken(){const r=await api().copy_token();
 toast(r.ok?'Token 已复制':'复制失败');}
function askRegen(){ask('重新生成 Token',
 '旧 Token 立即失效（重启服务后生效），Agent 侧需同步更新。',async()=>{
 const r=await api().regen_token();
 document.getElementById('token').textContent=r.token_masked;
 if(r.running)ask('重新生成 Token','新 Token 已保存。现在重启服务使其生效吗？',
  ()=>act('restart_service'));else toast('新 Token 已保存');});}
async function saveHost(){const r=await api().save_host(
 document.getElementById('host').value);
 if(!r.ok){toast(r.error);return;}
 if(r.running)ask('监听地址','已保存。现在重启服务使其生效吗？',
  ()=>act('restart_service'));else toast('已保存，重启服务后生效');}
async function saveIps(){const r=await api().save_ips(
 document.getElementById('ips').value);
 if(!r.ok){toast(r.error);return;}
 if(r.running)ask('允许 IP','已保存。现在重启服务使其生效吗？',
  ()=>act('restart_service'));else toast('已保存，重启服务后生效');}
function fmtUp(sec){sec=Math.max(0,Math.floor(sec));
 if(sec<60)return sec+' 秒';
 const d=Math.floor(sec/86400),h=Math.floor(sec%86400/3600),
 m=Math.floor(sec%3600/60);
 if(d)return d+' 天 '+h+' 小时';
 if(h)return h+' 小时 '+m+' 分';
 return m+' 分钟';}
function tickUptime(){if(document.hidden)return;
 const t=(isRunning&&upBase!=null)
  ?fmtUp(upBase+(Date.now()-upAt)/1000):'—';
 setText('m-uptime',t);}
function renderLog(){const q=document.getElementById('log-q').value.trim().toLowerCase();
 const lv=document.getElementById('log-level').value;
 const all=logLines.filter(t=>(!lv||t.includes(' '+lv+' ')||t.includes('['+lv+']'))
  &&(!q||t.toLowerCase().includes(q)));
 // Rendering 500 DOM rows on every keystroke stutters; the tail
 // is what matters, full text stays in the log file.
 const rows=all.slice(-300);
 const e=document.getElementById('log');
 e.innerHTML=rows.length?rows.map(t=>{
  const m=t.match(/\b(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b/);
  const d=document.createElement('div');
  d.className='ln'+(m?' lv-'+m[1]:'');d.textContent=t;return d.outerHTML;
 }).join(''):'<div class="empty">没有匹配的日志</div>';
 document.getElementById('log-count').textContent=
  all.length+' / '+logLines.length+' 行'+
  (all.length>rows.length?'（显示最后 '+rows.length+' 行）':'');
 e.scrollTop=e.scrollHeight;}
async function exportKit(){const r=await api().export_agentkit(document.getElementById('kit-config').checked);
 toast(r.ok?'已导出到桌面，拖给 Agent 即可':'导出失败');}
async function loadLog(){const t=await api().get_log();
 logLines=t?t.split(/\r?\n/).filter(x=>x.trim()):[];renderLog();}
window.addEventListener('pywebviewready',()=>{refresh();
 setInterval(refresh,5000);setInterval(tickUptime,1000);});
document.addEventListener('visibilitychange',()=>{
 if(!document.hidden){refresh();tickUptime();}});
</script></body></html>"""

for _name, _svg in _ICONS.items():
    PANEL_HTML = PANEL_HTML.replace(f"__ICON_{_name}__", _svg)

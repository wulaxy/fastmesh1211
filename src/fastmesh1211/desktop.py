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

from . import __version__, clipboard, control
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


class PanelApi:
    """JS bridge. Token never reaches JS except masked."""

    def __init__(self, app: DesktopApp):
        self._app = app
        # autostart_enabled() spawns schtasks (~30ms); the panel
        # refreshes every 5s, so cache it and invalidate on toggle.
        self._autostart_cache: tuple[float, bool] | None = None
        # Update download progress, polled by JS while downloading.
        self._update_progress: dict = {"state": "idle"}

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
            "auto_update_check": settings.auto_update_check,
            "admission_mode": settings.admission_mode,
            "token_masked": control.mask_token(settings.token)
            if settings.token else (
                "已吊销" if settings.legacy_token_mode == "revoked"
                else "已哈希存储" if settings.legacy_token_mode
                == "hashed" else "（未生成）"),
            "legacy_token_mode": settings.legacy_token_mode,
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
        # clipboard.copy_text declares pointer-sized ctypes types
        # and reads back; a private copy here truncated the 64-bit
        # handle, emptied the clipboard and always failed (0.10.33).
        if not settings.token:
            return {"ok": False}
        try:
            return {"ok": clipboard.copy_text(settings.token)}
        except Exception:
            return {"ok": False}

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

    def get_timeline(self, limit: int = 100) -> dict:
        from .intent import ConfirmationStore
        from .protocol import ProtocolStore
        store = ProtocolStore(data_dir=settings.data_dir,
                              restart_honesty=False)
        confirmations = ConfirmationStore(
            data_dir=settings.data_dir)
        return {"tasks": store.list_tasks(30),
                "executions": store.timeline(limit),
                "operations": store.list_operations(limit),
                "sessions": store.sessions(20),
                "activity": store.derived_activity(),
                "agents_activity": store.activity_list(),
                "stats": store.stats(),
                "confirmations": confirmations.list_pending()}

    def decide_confirmation(self, confirmation_id: str,
                            approve: bool) -> dict:
        """Owner-only L3 decision. This local panel bridge is the
        ONLY approval path — there is no HTTP approve route, so
        the token holder cannot approve its own high-risk action.
        Confirmation is bound to the exact params hash shown."""
        from .intent import ConfirmationStore
        store = ConfirmationStore(data_dir=settings.data_dir)
        try:
            item = store.decide(confirmation_id, bool(approve))
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            return {"ok": False,
                    "error": str(detail or exc)}
        if item is None:
            return {"ok": False, "error": "confirmation not found"}
        return {"ok": True, "confirmation": item,
                **self.get_timeline(100)}

    # ------------------------------------------------ multi-agent
    def get_agents(self) -> dict:
        """Agent registry + presence facts for the panel page.
        Hashes/plaintext never cross this bridge (rotate/create
        return a fresh token exactly once)."""
        from .agents import AgentStore, PresenceStore, agent_summaries
        from .protocol import ProtocolStore
        store = AgentStore(data_dir=settings.data_dir)
        presence = PresenceStore(data_dir=settings.data_dir)
        protocol = ProtocolStore(data_dir=settings.data_dir,
                                 restart_honesty=False)
        lease = (presence.snapshot().get("lease"))
        summary = agent_summaries(store, presence,
                                  tasks=protocol.list_tasks(100),
                                  lease=lease)
        stats = {r["agent_id"]: r
                 for r in protocol.stats().get("per_agent", [])}
        for row in summary["agents"]:
            row["stats"] = stats.get(row["agent_id"], {})
            row["derived_activity"] = protocol.derived_activity(
                row["agent_id"])
        summary["legacy"]["stats"] = stats.get("legacy", {})
        summary["legacy"]["derived_activity"] = \
            protocol.derived_activity("legacy")
        summary["legacy"]["plaintext_present"] = bool(settings.token)
        return {"ok": True, **summary}

    def create_agent(self, agent_id: str, display_name: str,
                     tier: str = "operate") -> dict:
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        try:
            agent = store.create_agent(agent_id, display_name, tier)
            _meta, token = store.issue_token(agent["agent_id"])
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        # Shown once in the panel; only the hash is stored.
        return {"ok": True, "agent": agent, "token_once": token,
                **self.get_agents()}

    def rotate_agent(self, agent_id: str) -> dict:
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        try:
            _meta, token = store.issue_token(str(agent_id))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "token_once": token,
                **self.get_agents()}

    def revoke_agent(self, agent_id: str) -> dict:
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        if not store.revoke_agent(str(agent_id)):
            return {"ok": False, "error": "agent not found"}
        self._force_release_lease(str(agent_id))
        return {"ok": True, **self.get_agents()}

    def _force_release_lease(self, agent_id: str | None) -> None:
        import json as _json
        import time as _time
        settings.ensure_dirs()
        path = settings.data_dir / "lease-control.json"
        path.write_text(_json.dumps(
            {"at": _time.time(), "agent_id": agent_id}),
            encoding="utf-8")

    def force_release_lease(self, agent_id: str = "") -> dict:
        self._force_release_lease(str(agent_id) or None)
        return {"ok": True, **self.get_agents()}

    def revoke_legacy(self) -> dict:
        """Revoke the shared legacy token: registry flag (service
        rejects immediately), plaintext removed from config and
        token file, no regeneration."""
        from .agents import AgentStore
        AgentStore(data_dir=settings.data_dir).revoke_legacy()
        settings.token = ""
        settings.legacy_token_mode = "revoked"
        control.save_config(settings, {
            "token": "", "legacy_token_mode": "revoked"})
        try:
            if settings.token_file and settings.token_file.is_file():
                settings.token_file.unlink()
        except OSError:
            pass
        return {"ok": True, **self.get_agents()}

    def update_agent_card(self, agent_id: str, display_name: str,
                          tier: str, capabilities: dict,
                          expires_at: str = "",
                          allowed_ips: str = "") -> dict:
        """Identity-card save: rename + capability checkboxes +
        optional expiry/IP binding. Owner-panel only — there is
        deliberately no HTTP route for this."""
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        try:
            agent = store.update_agent(
                str(agent_id), display_name=display_name,
                tier=tier, capabilities=capabilities or {},
                expires_at=(expires_at or "").strip() or None,
                allowed_ips=allowed_ips or "")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if agent is None:
            return {"ok": False, "error": "agent not found"}
        return {"ok": True, "agent": agent, **self.get_agents()}

    def delete_agent(self, agent_id: str) -> dict:
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        if not store.delete_agent(str(agent_id)):
            return {"ok": False, "error": "agent not found"}
        self._force_release_lease(str(agent_id))
        return {"ok": True, **self.get_agents()}

    # ------------------------------------------------ mailbox
    def get_mailbox(self, limit: int = 200) -> dict:
        """Owner view: every message, no private channel."""
        from .mailbox import MailboxStore
        store = MailboxStore(data_dir=settings.data_dir)
        return {"ok": True, "messages": store.list_all(limit),
                "agents": self.get_agents().get("agents", [])}

    def owner_send_mail(self, to_agent_id: str, body: str,
                        msg_type: str = "note") -> dict:
        from .mailbox import MailboxStore
        store = MailboxStore(data_dir=settings.data_dir)
        try:
            message = store.send(
                from_agent_id="owner",
                to_agent_id=str(to_agent_id).strip().lower(),
                msg_type=msg_type or "note", body=str(body or ""))
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            return {"ok": False, "error": str(detail or exc)}
        return {"ok": True, "message": message,
                **self.get_mailbox()}

    def resolve_mail(self, message_id: str) -> dict:
        from .mailbox import MailboxStore
        store = MailboxStore(data_dir=settings.data_dir)
        try:
            store.resolve(str(message_id), "owner")
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            return {"ok": False, "error": str(detail or exc)}
        return {"ok": True, **self.get_mailbox()}

    def copy_text(self, text: str) -> dict:
        try:
            return {"ok": clipboard.copy_text(str(text or ""))}
        except Exception:
            return {"ok": False}

    def get_log(self) -> str:
        return control.tail_log(settings, lines=500)

    def open_log_dir(self) -> dict:
        settings.ensure_dirs()
        if sys.platform == "win32":
            os.startfile(settings.log_dir)  # noqa: S606 - local folder
        else:
            subprocess.Popen(["xdg-open", str(settings.log_dir)])
        return {"ok": True}

    def export_agentkit(self) -> dict:
        """Write FastMesh-AgentKit.zip to the Desktop for drag-and-drop
        into another agent. Token-free by design (0.10.36): skills/docs/
        install only, no token, no connection config, no real IP. The
        owner issues a per-agent token in the panel (capability scope
        on the identity card) and delivers it separately."""
        import zipfile
        roots = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
        roots.append(Path(__file__).resolve().parents[2])
        files = {
            "README-接入说明.md": "agentkit/README.md",
            "SKILL.md": "SKILL.md",
            "docs/AGENTS.md": "docs/AGENTS.md",
            "docs/API.md": "docs/API.md",
            "mcp_server.py": "src/fastmesh1211/mcp_server.py",
            "client.py": "src/fastmesh1211/client.py",
            "AGENTS.md": "AGENTS.md",
            "START-HERE.md": "agentkit/START-HERE.md",
            "CONNECT.md": "agentkit/CONNECT.md",
            "install.py": "agentkit/install.py",
            "manifest.json": "agentkit/manifest.json",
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
                for root in roots:
                    sk = root / "skills"
                    if sk.is_dir():
                        for f in sorted(sk.rglob("*")):
                            if f.is_file():
                                z.write(f, "FastMesh-AgentKit/skills/"
                                        + f.relative_to(sk).as_posix())
                        break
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

    def set_admission(self, strict: bool) -> dict:
        mode = "strict" if strict else "audit"
        settings.admission_mode = mode
        control.save_config(settings, {"admission_mode": mode})
        return {"ok": True, "admission_mode": mode}

    def reconcile_execution(self, task_id: str, execution_id: str,
                            action: str) -> dict:
        """Panel reconcile at the Operation layer (taskless ops
        included); task_id may be empty for taskless operations."""
        from .protocol import ProtocolStore
        store = ProtocolStore(data_dir=settings.data_dir,
                              restart_honesty=False)
        try:
            op = store.reconcile_operation(
                execution_id, action, note="panel")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if op is None:
            return {"ok": False, "error": "operation not found"}
        return {"ok": True, **self.get_timeline(100)}

    def set_auto_update(self, enabled: bool) -> dict:
        settings.auto_update_check = bool(enabled)
        control.save_config(settings,
                            {"auto_update_check": bool(enabled)})
        return {"ok": True}

    def check_update(self, force: bool = False) -> dict:
        # Lazy import: update.py pulls urllib.request (~80ms) and
        # must not slow panel startup; first check pays it once.
        from . import update

        return update.check(__version__, settings.data_dir,
                            force=bool(force))

    def skip_update(self, version: str) -> dict:
        from . import update

        update.skip(settings.data_dir, str(version or ""))
        return {"ok": True}

    def get_update_progress(self) -> dict:
        return dict(self._update_progress)

    def download_update(self) -> dict:
        """User clicked 下载并安装: download, verify SHA-256, then
        launch the installer normally (never silent).  JS polls
        get_update_progress() meanwhile."""
        from . import update

        if self._update_progress.get("state") == "downloading":
            return {"ok": False, "error": "正在下载中"}
        self._update_progress = {"state": "downloading",
                                 "done": 0, "total": 0}
        downloads = Path.home() / "Downloads"
        dest_dir = downloads if downloads.is_dir() else settings.data_dir

        def progress(done: int, total: int) -> None:
            self._update_progress = {"state": "downloading",
                                     "done": done, "total": total}

        try:
            path = update.download_installer(
                settings.data_dir, dest_dir, progress=progress)
        except Exception as exc:
            self._update_progress = {"state": "error",
                                     "error": str(exc)}
            return {"ok": False, "error": str(exc)}
        self._update_progress = {"state": "done", "path": str(path)}
        try:
            if sys.platform == "win32":
                os.startfile(path)  # noqa: S606 - verified installer
            else:
                subprocess.Popen([str(path)])
        except Exception as exc:
            return {"ok": False,
                    "error": f"已下载到 {path}，但启动安装程序失败：{exc}"}
        return {"ok": True, "path": str(path)}

    def get_recent_events(self, limit: int = 5) -> dict:
        from . import events

        recent = []
        for event in events.read_recent(settings.data_dir,
                                        limit=int(limit)):
            payload = event.get("payload") or {}
            recent.append({
                "ts": event.get("ts"),
                "type": event.get("type"),
                "cwd": event.get("cwd"),
                "notification_type": payload.get("notification_type"),
            })
        return {"events": recent}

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
            settings.auto_update_check = fresh.auto_update_check
            settings.admission_mode = fresh.admission_mode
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
    "download": _icon('<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
                      '<polyline points="7 10 12 15 17 10"/>'
                      '<line x1="12" y1="15" x2="12" y2="3"/>'),
    "bell": _icon('<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/>'
                  '<path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>'),
}

PANEL_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>FastMesh</title>
<style>
:root{--ink:#0f172a;--body:#334155;--muted:#52637a;--faint:#64748b;
 --line:#e8eef5;--blue:#2563eb;--blue-dark:#1d4ed8;--blue-soft:#eff6ff}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"Microsoft YaHei UI",system-ui,sans-serif;background:#fbfcfe;
 color:var(--ink);display:flex;height:100vh;overflow:hidden;font-size:14px}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-thumb{background:#cbd5e1;border-radius:5px;
 border:3px solid transparent;background-clip:padding-box}
::-webkit-scrollbar-thumb:hover{background:#94a3b8;border:3px solid transparent;
 background-clip:padding-box}
::-webkit-scrollbar-track{background:transparent}
aside{width:188px;background:#fff;border-right:1px solid var(--line);
 display:flex;flex-direction:column;padding:22px 12px 16px;flex-shrink:0}
.logo{font-size:17px;font-weight:700;padding:0 10px 20px;letter-spacing:.01em}
nav{display:flex;flex-direction:column;gap:2px}
nav button{display:flex;align-items:center;gap:10px;padding:9px 12px;border:0;
 border-radius:9px;background:transparent;color:var(--body);font:inherit;
 cursor:pointer;text-align:left}
nav button svg{width:18px;height:18px;flex-shrink:0}
nav button:hover{background:#f1f5f9}
nav button.active{background:var(--blue-soft);color:var(--blue);font-weight:600}
nav button:focus-visible,.exit:focus-visible,.link:focus-visible{
 outline:2px solid #93c5fd;outline-offset:1px}
.exit{margin-top:auto;display:flex;align-items:center;gap:10px;padding:9px 12px;
 border:0;border-radius:9px;background:transparent;color:var(--faint);
 font:inherit;cursor:pointer;text-align:left}
.exit svg{width:18px;height:18px}
.exit:hover{background:#fef2f2;color:#dc2626}
main{flex:1;padding:30px 36px;overflow-y:auto}
.wrap{max-width:760px;margin:0 auto}
.page{display:none}.page.active{display:block}
h1{font-size:19px;font-weight:650;margin-bottom:22px}
.sect{margin-bottom:30px}
.sect>h2{font-size:12px;font-weight:600;color:var(--faint);
 letter-spacing:.08em;margin-bottom:4px}
.sect-head{display:flex;align-items:center;justify-content:space-between;
 margin-bottom:4px}
.sect-head h2{font-size:12px;font-weight:600;color:var(--faint);
 letter-spacing:.08em}
.row{display:flex;align-items:center;justify-content:space-between;gap:16px;
 padding:14px 2px;border-top:1px solid var(--line)}
.row:first-of-type{border-top:0}
.label{font-weight:600;display:flex;align-items:center;gap:8px}
.label svg{width:17px;height:17px;color:var(--blue)}
.sub{color:var(--muted);font-size:12.5px;margin-top:3px;line-height:1.55}
.hint{color:var(--muted);font-size:12.5px;line-height:1.65;margin-top:14px}
/* overview status */
.status{display:flex;align-items:center;gap:11px;padding:2px 2px 0}
.dot{width:10px;height:10px;border-radius:50%;background:#cbd5e1;flex-shrink:0;
 transition:background .25s,box-shadow .25s}
.dot.on{background:#22c55e;box-shadow:0 0 0 4px #dcfce7}
.dot.busy{background:#f59e0b;box-shadow:0 0 0 4px #fef3c7;
 animation:pulse 1s ease-in-out infinite}
@keyframes pulse{50%{box-shadow:0 0 0 7px rgba(245,158,11,.12)}}
.status b{font-size:18px;font-weight:650}
.pid{margin-left:auto;color:var(--faint);font-size:12px;
 font-variant-numeric:tabular-nums}
.meta{display:flex;flex-wrap:wrap;gap:8px 26px;padding:14px 2px 0;
 color:var(--muted);font-size:13px}
.meta .k{color:var(--faint);margin-right:7px}
.meta .v{color:var(--ink);font-weight:550;
 font-variant-numeric:tabular-nums}
.meta .v.mono{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;
 font-size:12.5px}
.upd-link{color:var(--blue);cursor:pointer;font-weight:550}
.upd-link:hover{text-decoration:underline}
.upd-link:focus-visible{outline:2px solid #93c5fd;outline-offset:2px;
 border-radius:4px}
.btns{display:flex;gap:10px;margin-top:20px}
button.btn{display:inline-flex;align-items:center;gap:7px;padding:9px 18px;
 border-radius:10px;border:1px solid #dbe4ef;background:#fff;color:#1e293b;
 font:inherit;font-weight:550;cursor:pointer;
 transition:background .15s,border-color .15s}
button.btn svg{width:16px;height:16px}
button.btn:hover:not(:disabled){background:#f4f8fd;border-color:#c3d5ec}
button.btn:active:not(:disabled){transform:scale(.98)}
button.btn:focus-visible{outline:none;border-color:var(--blue);
 box-shadow:0 0 0 3px #dbeafe}
button.btn.primary{background:var(--blue);border-color:var(--blue);color:#fff}
button.btn.primary:hover:not(:disabled){background:var(--blue-dark);
 border-color:var(--blue-dark)}
button.btn.danger:hover:not(:disabled){background:#fef2f2;border-color:#fecaca;
 color:#dc2626}
button.btn:disabled{background:#eef2f7;border-color:#e2e8f0;color:#94a3b8;
 cursor:default;box-shadow:none}
button.btn.small{padding:6px 13px;font-size:13px;border-radius:8px}
button.btn.ghost{border-color:transparent;background:transparent;
 color:var(--muted)}
button.btn.ghost:hover:not(:disabled){background:#eef2f7;border-color:transparent}
button.btn .spinner{display:none;width:15px;height:15px;border-radius:50%;
 border:2px solid rgba(37,99,235,.25);border-top-color:var(--blue);
 animation:spin .7s linear infinite}
button.btn.primary .spinner{border-color:rgba(255,255,255,.35);
 border-top-color:#fff}
button.btn.loading .spinner{display:block}
button.btn.loading svg{display:none}
@keyframes spin{to{transform:rotate(360deg)}}
/* update banner */
#upd-banner{display:none;background:var(--blue-soft);border:1px solid #dbeafe;
 border-radius:12px;padding:14px 16px;margin-bottom:22px}
#upd-banner.show{display:block}
#upd-banner .t{font-weight:650;display:flex;align-items:center;gap:8px}
#upd-banner .t svg{width:16px;height:16px;color:var(--blue)}
#upd-notes{color:var(--muted);font-size:12.5px;line-height:1.6;margin-top:5px;
 display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;
 overflow:hidden}
#upd-actions{display:flex;gap:8px;margin-top:11px;align-items:center}
#upd-progress{display:none;margin-top:11px;color:var(--muted);font-size:12.5px}
#upd-bar{height:4px;background:#dbeafe;border-radius:2px;margin-top:7px;
 overflow:hidden}
#upd-bar i{display:block;height:100%;width:0;background:var(--blue);
 border-radius:2px;transition:width .3s}
/* switches */
.switch{position:relative;width:44px;height:25px;flex-shrink:0;cursor:pointer}
.switch input{position:absolute;inset:0;opacity:0;margin:0;cursor:pointer}
.switch i{position:absolute;inset:0;background:#d3dce6;border-radius:999px;
 transition:.15s;pointer-events:none}
.switch i:before{content:"";position:absolute;width:19px;height:19px;left:3px;
 top:3px;background:#fff;border-radius:50%;transition:.15s;
 box-shadow:0 1px 3px rgba(15,23,42,.25)}
.switch input:checked+i{background:var(--blue)}
.switch input:checked+i:before{transform:translateX(19px)}
.switch input:focus-visible+i{box-shadow:0 0 0 3px #bfdbfe}
.switch input:disabled{cursor:not-allowed}
.switch input:disabled+i{background:repeating-linear-gradient(45deg,
 #e6ecf3 0 6px,#f1f5f9 6px 12px)}
.switch input:disabled+i:before{background:#f8fafc;
 box-shadow:0 1px 2px rgba(15,23,42,.12)}
.state{font-size:12px;color:var(--faint);white-space:nowrap}
.state.on{color:var(--blue);font-weight:600}
.state.warn{color:#b45309;font-weight:600}
.row-main{min-width:0}
.row-side{display:flex;align-items:center;gap:12px;flex-shrink:0}
.token{font-family:Consolas,monospace;background:#f1f5f9;
 border:1px solid #e2e8f0;border-radius:8px;padding:7px 13px;color:var(--ink);
 font-size:13px}
.token-row{flex-wrap:wrap}
.token-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.text-input{flex:1;padding:9px 12px;border:1px solid #cbd5e1;
 border-radius:9px;font:inherit;color:var(--ink);background:#fff;outline:none;
 min-width:0}
.text-input:focus{border-color:var(--blue);box-shadow:0 0 0 3px #dbeafe}
textarea{width:100%;height:96px;border:1px solid #cbd5e1;border-radius:10px;
 padding:10px 12px;font-family:Consolas,monospace;font-size:13px;
 color:var(--ink);background:#fff;resize:vertical;outline:none}
textarea:focus{border-color:var(--blue);box-shadow:0 0 0 3px #dbeafe}
.field{padding:14px 2px;border-top:1px solid var(--line)}
.field:first-of-type{border-top:0}
.logbar{display:flex;gap:8px;align-items:center;margin-bottom:12px;flex-wrap:wrap}
.logbar input,.logbar select{border:1px solid #cbd5e1;border-radius:9px;
 padding:8px 12px;font-size:13px;color:var(--ink);background:#fff;outline:none}
.logbar input{flex:1;min-width:160px}
.logbar input:focus,.logbar select:focus{border-color:var(--blue);
 box-shadow:0 0 0 3px #dbeafe}
.logcount{color:var(--muted);font-size:12px}
div.log{background:#0f172a;border-radius:12px;padding:12px 16px;
 font-family:Consolas,monospace;font-size:12px;line-height:1.7;height:380px;
 overflow:auto;color:#cbd5e1}
div.log .ln{white-space:pre-wrap;word-break:break-all;padding:1px 6px;
 border-radius:4px}
div.log .ln:hover{background:#1e293b}
div.log .lv-ERROR,div.log .lv-CRITICAL{color:#fca5a5}
div.log .lv-WARNING{color:#fcd34d}
div.log .lv-DEBUG{color:#7d8ea3}
div.log .empty{color:#7d8ea3;padding:8px 6px}
.ev{display:flex;gap:12px;align-items:baseline;padding:9px 2px;
 border-top:1px solid var(--line);font-size:13px}
.ev:first-child{border-top:0}
.ev time{color:var(--faint);font-size:12px;white-space:nowrap;
 font-variant-numeric:tabular-nums}
.ev .etype{font-weight:600;color:#1e293b;white-space:nowrap}
.ev .ecwd{color:var(--muted);overflow:hidden;text-overflow:ellipsis;
 white-space:nowrap}
.ev-empty{color:var(--muted);font-size:13px;padding:10px 2px;line-height:1.6}
.about-name{font-size:24px;font-weight:700}
.about-ver{display:flex;align-items:center;gap:14px;margin:8px 0 18px;
 color:var(--muted);font-size:13px}
.layer{display:flex;gap:16px;padding:11px 2px;border-top:1px solid var(--line);
 font-size:13px;line-height:1.6}
.layer:first-of-type{border-top:0}
.layer b{flex-shrink:0;width:52px}
.layer span{color:var(--muted)}
.link{display:flex;align-items:center;gap:8px;color:var(--blue);cursor:pointer;
 padding:6px 0;width:fit-content;background:none;border:0;font:inherit}
.link svg{width:15px;height:15px}
.link:hover{text-decoration:underline}
.check{display:flex;gap:9px;align-items:center;font-size:13px;
 color:var(--body);cursor:pointer;padding:6px 0}
.check input{width:16px;height:16px;accent-color:var(--blue);cursor:pointer}
.check input:focus-visible{outline:2px solid #93c5fd;outline-offset:2px}
#toast{position:fixed;bottom:24px;left:50%;
 transform:translateX(-50%) translateY(6px);
 background:#0f172a;color:#fff;padding:11px 20px;border-radius:11px;
 box-shadow:0 10px 30px -8px rgba(15,23,42,.45);
 opacity:0;pointer-events:none;transition:.22s;font-size:13px;z-index:50;
 max-width:80vw;text-align:center}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
#toast.error{background:#b91c1c}
#modal{position:fixed;inset:0;background:rgba(15,23,42,.45);display:none;
 align-items:center;justify-content:center;z-index:60}
#modal.show{display:flex}
.dialog{background:#fff;border-radius:14px;padding:24px;width:360px;
 box-shadow:0 12px 40px rgba(15,23,42,.25)}
.dialog h2{font-size:16px;margin-bottom:10px}
.dialog p{color:#475569;line-height:1.6;margin-bottom:20px}
.dialog p.token-once{font-family:Consolas,monospace;font-size:13px;background:#f1f5f9;border:1px solid #e2e8f0;border-radius:9px;padding:11px 13px;word-break:break-all;user-select:text;-webkit-user-select:text;cursor:text}
.dialog .btns{justify-content:flex-end;margin-top:0}
</style></head><body>
<aside>
 <div class="logo">FastMesh</div>
 <nav>
  <button data-page="home" class="active">__ICON_dashboard__概览</button>
  <button data-page="listeners">__ICON_bell__监听</button>
  <button data-page="timeline">__ICON_logs__时间线</button>
  <button data-page="agents">__ICON_key__Agent</button>
  <button data-page="mailbox">__ICON_bell__信箱</button>
  <button data-page="settings">__ICON_settings__设置</button>
  <button data-page="logs">__ICON_logs__日志</button>
  <button data-page="agent">__ICON_key__接入</button>
  <button data-page="about">__ICON_info__关于</button>
 </nav>
 <button class="exit" onclick="showExit()">__ICON_power__退出程序</button>
</aside>
<main><div class="wrap">
 <section class="page active" id="page-home">
  <h1>概览</h1>
  <div id="upd-banner">
   <div class="t">__ICON_download__<span id="upd-title">有新版本</span></div>
   <div id="upd-notes"></div>
   <div id="upd-actions">
    <button class="btn primary small" id="upd-download"
     onclick="downloadUpdate()">下载并安装</button>
    <button class="btn ghost small" onclick="skipUpdate()">跳过此版本</button>
    <button class="btn ghost small" onclick="dismissUpdate()">关闭</button>
   </div>
   <div id="upd-progress"><span id="upd-progress-text">正在下载…</span>
    <div id="upd-bar"><i></i></div></div>
  </div>
  <div class="sect">
   <div class="status"><span class="dot" id="dot"></span><b id="status">检测中…</b>
    <span class="pid" id="m-pid" hidden></span></div>
   <div class="meta">
    <span><span class="k">监听</span><span class="v mono" id="m-listen">—</span></span>
    <span><span class="k">运行时长</span><span class="v" id="m-uptime">—</span></span>
    <span><span class="k">版本</span><span class="v" id="m-version">—</span>
     <span class="upd-link" id="upd-state" tabindex="0" role="button"
      onclick="checkUpdate(true)"
      onkeydown="if(event.key==='Enter'||event.key===' ')checkUpdate(true)"></span></span>
   </div>
   <div class="btns">
    <button class="btn primary" id="btn-start" onclick="act('start_service')">__ICON_play__<span>启动</span><span class="spinner"></span></button>
    <button class="btn danger" id="btn-stop" onclick="act('stop_service')">__ICON_stop__<span>停止</span><span class="spinner"></span></button>
    <button class="btn" id="btn-restart" onclick="act('restart_service')">__ICON_restart__<span>重启</span><span class="spinner"></span></button>
   </div>
   <p class="hint">关闭窗口后在托盘继续运行</p>
  </div>
  <div class="sect">
   <div class="sect-head"><h2>最近事件</h2>
    <button class="btn ghost small" onclick="goPage('listeners')">查看全部</button></div>
   <div id="home-events"><div class="ev-empty">加载中…</div></div>
  </div>
 </section>
 <section class="page" id="page-listeners">
  <h1>监听</h1>
  <div class="sect" id="adapter-list"><div class="ev-empty">加载中…</div></div>
  <div class="sect">
   <div class="sect-head"><h2>最近事件</h2>
    <button class="btn ghost small" onclick="loadListeners()">刷新</button></div>
   <div id="event-list"><div class="ev-empty">暂无事件</div></div>
  </div>
  <p class="hint">开启后，软件完成任务或等待确认时主动通知 Agent，不用盯着屏幕。各软件的注意事项写在它名字下面。</p>
 </section>
 <section class="page" id="page-timeline">
  <h1>时间线</h1>
  <div class="sect">
   <div class="sect-head"><h2>任务与执行</h2>
    <button class="btn ghost small" onclick="loadTimeline()">刷新</button></div>
   <div id="timeline-stats" class="hint"></div>
   <div id="confirm-list"></div>
   <div id="timeline-list"><div class="ev-empty">加载中…</div></div>
  </div>
  <p class="hint">只记录电脑能证明的：任务、执行、效果证据。状态未知表示一段时间没收到 Agent 的下一步，不代表它离线。</p>
 </section>
 <section class="page" id="page-agents">
  <h1>Agent 与 Token</h1>
  <div class="sect">
   <div class="sect-head"><h2>已登记 Agent</h2>
    <button class="btn ghost small" onclick="loadAgents()">刷新</button></div>
   <div id="agent-list"><div class="ev-empty">加载中…</div></div>
  </div>
  <div class="sect"><h2>新增 Agent</h2>
   <div style="display:flex;gap:8px;flex-wrap:wrap;padding:12px 2px">
    <input id="new-agent-id" class="text-input" style="flex:1;min-width:120px"
     placeholder="ID（英文，如 muse-1）" spellcheck="false">
    <input id="new-agent-name" class="text-input" style="flex:1;min-width:120px"
     placeholder="显示名" spellcheck="false">
    <select id="new-agent-tier" class="text-input" style="flex:0 0 130px">
     <option value="operate">operate 可操作</option>
     <option value="readonly">readonly 只读</option>
    </select>
    <button class="btn primary" onclick="createAgent()">创建并发 Token</button>
   </div>
   <p class="hint">一个 Agent 一份 Token，电脑只存哈希，现有 Token 的原文无法查看或复制；丢了就点该 Agent 的「发新 Token 并复制」，旧的随即失效。吊销只影响对应 Agent。</p>
  </div>
 </section>
 <section class="page" id="page-mailbox">
  <h1>信箱</h1>
  <div class="sect">
   <div class="sect-head"><h2>Agent 之间的留言（你能看到全部）</h2>
    <button class="btn ghost small" onclick="loadMailbox()">刷新</button></div>
   <div id="mail-list"><div class="ev-empty">加载中…</div></div>
  </div>
  <div class="sect"><h2>以主人身份发一条</h2>
   <div style="display:flex;gap:8px;flex-wrap:wrap;padding:12px 2px">
    <select id="mail-to" class="text-input" style="flex:0 0 180px"></select>
    <input id="mail-body" class="text-input" style="flex:1;min-width:200px"
     placeholder="内容（对方下次查信箱时看到，不会推送）">
    <button class="btn primary" onclick="ownerSendMail()">发送</button>
   </div>
   <p class="hint">信箱是存转发：只保证存下，不保证对方马上看到。Agent 之间的消息不是你的授权，高风险操作仍要你在时间线批准。</p>
  </div>
 </section>
 <section class="page" id="page-settings">
  <h1>设置</h1>
  <div class="sect"><h2>通用</h2>
   <div class="row"><div class="row-main"><div class="label">开机自启</div>
    <div class="sub">登录后进入托盘并启动服务</div></div>
    <label class="switch"><input type="checkbox" id="autostart"
     onchange="setAutostart(this)"><i></i></label></div>
   <div class="row"><div class="row-main"><div class="label">自动检查更新</div>
    <div class="sub">打开面板时查一次 GitHub 新版本，有更新才提示，不会自动下载</div></div>
    <label class="switch"><input type="checkbox" id="auto-update"
     onchange="setAutoUpdate(this)"><i></i></label></div>
  </div>
  <div class="sect"><h2>气泡与接管</h2>
   <div class="row"><div class="row-main"><div class="label">控制光晕</div>
    <div class="sub">Agent 接管鼠标键盘时气泡周围闪蓝光；你接管时变琥珀色</div></div>
    <label class="switch"><input type="checkbox" id="ov-glow"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div class="row-main"><div class="label">控制标识</div>
    <div class="sub">顶部气泡一直显示 Agent 状态（等待操作/操作类型）</div></div>
    <label class="switch"><input type="checkbox" id="ov-badge"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div class="row-main"><div class="label">用户接管暂停</div>
    <div class="sub">你抢鼠标键盘时暂停 Agent，点顶部气泡或托盘菜单继续</div></div>
    <label class="switch"><input type="checkbox" id="ov-takeover"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div class="row-main"><div class="label">允许 Agent 申请恢复</div>
    <div class="sub">暂停时 Agent 可弹窗申请继续，你点允许才恢复（远程桌面看不见气泡时用）</div></div>
    <label class="switch"><input type="checkbox" id="ov-resume-req"
     onchange="setOverlay()"><i></i></label></div>
  </div>
  <div class="sect"><h2>安全</h2>
   <div class="row"><div class="row-main"><div class="label">写操作准入</div>
    <div class="sub">按身份与身份卡能力准入；每个写操作执行前自动记录 Operation，任务可选（委派/长目标才显式建）。带错任务 id 会被拒绝，不会降级。</div></div></div>
   <div class="row token-row"><div class="row-main">
    <div class="label">__ICON_key__旧 Token（共用）</div>
    <div class="sub">多 Agent 迁移期双接受；各 Agent 的 Token 在「Agent」页管理。两个 Agent 都换上自己的 Token 后，在这里吊销旧的。</div></div>
    <div class="token-actions">
     <span class="token" id="token">—</span>
     <button class="btn" id="btn-copy-token" onclick="copyToken()">__ICON_copy__复制</button>
     <button class="btn danger" onclick="askRevokeLegacy()">吊销旧 Token</button></div></div>
   <div class="field">
    <div class="label" style="margin-bottom:10px">监听地址</div>
    <div style="display:flex;gap:8px">
     <input id="host" class="text-input" spellcheck="false"
      placeholder="127.0.0.1 或 Tailscale 地址 100.x.x.x">
     <button class="btn primary" onclick="saveHost()">保存</button></div>
    <p class="hint">Agent 在另一台机器上时，填这台电脑的内网地址。不要填 0.0.0.0。</p>
   </div>
   <div class="field">
    <div class="label" style="margin-bottom:10px">__ICON_shield__允许访问的 IP</div>
    <textarea id="ips" spellcheck="false"></textarea>
    <div class="btns" style="justify-content:flex-end;margin-top:12px">
     <button class="btn primary" onclick="saveIps()">保存</button></div>
   </div>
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
   <button class="btn" onclick="api().open_log_dir()">__ICON_folder__打开目录</button>
  </div>
 </section>
 <section class="page" id="page-agent">
  <h1>Agent 接入</h1>
  <div class="sect">
   <div class="label">生成接入压缩包</div>
   <p class="sub" style="line-height:1.8;margin:8px 0 10px">
    把 Skills、MCP 适配器、接入文档打包成
    <b>FastMesh-AgentKit.zip</b>。导出到桌面后，拖给其他 Agent，
    它读完即可学会连接并操作这台电脑。</p>
   <div class="btns" style="margin-top:14px">
    <button class="btn primary" onclick="exportKit()">__ICON_folder__生成并导出到桌面</button></div>
   <p class="hint">接入包不含 Token 和连接配置，可以放心转发。<br>
    Token 在「Agent」页按身份单独创建、勾好能力范围，再单独给对应 Agent。</p>
  </div>
 </section>
 <section class="page" id="page-about">
  <div class="about-name">FastMesh</div>
  <div class="about-ver"><span id="about-ver">版本 —</span>
   <button class="btn small" id="about-check"
    onclick="checkUpdate(true)">__ICON_refresh__检查更新</button>
   <span id="about-upd-state"></span></div>
  <p style="line-height:1.8;color:var(--body)">FastMesh 为个人 AI Agent 提供安全、私有的
  本机执行接口。Agent 通过加密内网隧道访问本机服务，可执行命令、管理文件、
  操作图形界面，无需将任何端口暴露到公网。</p>
  <div class="sect" style="margin-top:20px">
   <div class="layer"><b>组网层</b><span>Overlay VPN 建立点对点加密内网，服务仅监听内网地址</span></div>
   <div class="layer"><b>执行层</b><span>FastAPI 结构化接口：命令、文件、截图与 GUI 操作</span></div>
   <div class="layer"><b>兜底层</b><span>SSH 保留为服务不可用时的恢复通道</span></div>
   <div class="layer"><b>安全</b><span>Token 鉴权、来源 IP 白名单、审计日志与敏感参数脱敏</span></div>
  </div>
  <button class="link" onclick="api().open_url('repo')">GitHub 仓库__ICON_external__</button>
  <button class="link" onclick="api().open_url('docs')">API 文档__ICON_external__</button>
  <p class="hint" style="margin-top:22px">开源软件 · MIT License · © wulaxy</p>
 </section>
</div></main>
<div id="toast"></div>
<div id="modal"><div class="dialog"><h2 id="m-title"></h2><p id="m-text"></p>
 <div class="btns"><button class="btn" id="m-cancel" onclick="closeModal()">取消</button>
 <button class="btn primary" id="m-ok">确定</button></div></div></div>
<script>
const api = () => window.pywebview.api;
let busy=false, modalCb=null, upBase=null, upAt=0, isRunning=false, logLines=[];
let autoUpdate=true, upd=null, updDismissed=false, updDownloading=false;
function goPage(name){
 document.querySelectorAll('nav button').forEach(x=>
  x.classList.toggle('active',x.dataset.page===name));
 document.querySelectorAll('.page').forEach(p=>
  p.classList.toggle('active',p.id==='page-'+name));
 if(name==='logs')loadLog();
 if(name==='listeners')loadListeners();
 if(name==='timeline')loadTimeline();
 if(name==='agents')loadAgents();
 if(name==='mailbox')loadMailbox();
 if(name==='home')loadHomeEvents();
}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>goPage(b.dataset.page));
const EV_LABEL={'trae.task_stop':'Trae 任务完成','trae.notification':'Trae 通知','claude.task_stop':'Claude 任务完成','claude.notification':'Claude 通知','codex.task_stop':'Codex 任务完成','cursor.task_stop':'Cursor 任务完成','workbuddy.task_stop':'WorkBuddy 任务完成','workbuddy.notification':'WorkBuddy 通知','minimax.task_stop':'MiniMax 任务完成','minimax.notification':'MiniMax 等待批准','opencode.session_idle':'OpenCode 任务完成','opencode.session_error':'OpenCode 会话出错'};
function esc(t){const d=document.createElement('div');
 d.textContent=t==null?'':String(t);return d.innerHTML;}
function evRow(e){
 const t=e.ts?new Date(e.ts*1000).toLocaleString('zh-CN',
  {month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',
   second:'2-digit',hour12:false}):'';
 const label=EV_LABEL[e.type]||e.type;
 const extra=e.notification_type?' · '+e.notification_type:'';
 return '<div class="ev"><time>'+esc(t)+'</time>'+
  '<span class="etype">'+esc(label)+esc(extra)+'</span>'+
  '<span class="ecwd">'+esc(e.cwd||'')+'</span></div>';
}
function renderListeners(r){
 const list=document.getElementById('adapter-list');
 list.innerHTML=r.adapters.map(a=>{
  const usable=a.detected&&a.supported!==false&&!(a.conflict&&!a.enabled);
  let state,cls='';
  if(a.supported===false)state='暂不支持';
  else if(a.conflict&&!a.enabled){state='冲突，暂不能开启';cls=' warn';}
  else if(!a.detected)state='未检测到';
  else if(a.enabled){state='已开启';cls=' on';}
  else state='已关闭';
  const note=a.note||(!a.detected&&a.supported!==false
   ?'没检测到这个软件，装了之后重启面板即可开启':'');
  return '<div class="row"><div class="row-main"><div class="label">'+
   esc(a.name)+'</div><div class="sub">'+esc(a.description)+'</div>'+
   (note?'<div class="sub">'+esc(note)+'</div>':'')+'</div>'+
   '<div class="row-side"><span class="state'+cls+'">'+state+'</span>'+
   '<label class="switch"><input type="checkbox" data-adapter="'+
   esc(a.id)+'" '+(a.enabled?'checked':'')+(usable?'':' disabled')+
   ' onchange="setListener(this)"><i></i></label></div></div>';
 }).join('')||'<div class="ev-empty">暂无适配器</div>';
 const ev=document.getElementById('event-list');
 ev.innerHTML=r.events.length?r.events.map(evRow).join('')
  :'<div class="ev-empty">暂无事件</div>';
}
async function loadListeners(){
 try{renderListeners(await api().get_listeners());}catch(e){}}
const TL_STATUS={registered:'已登记',active:'进行中',waiting_user:'等待你',stale:'状态未知',needs_reconciliation:'结果未确认',offered:'等待接受委派',completed:'已完成',cancelled:'已取消',failed:'失败'};
const TL_EFFECT={confirmed:'效果已确认',not_confirmed:'结果未确认',violated:'效果不符',unknown:'效果未知',not_requested:'未验证',insufficient:'验证不足'};
const TL_CAT={success:'操作成功',failed:'操作失败',unknown:'结果未知',success_insufficient_verification:'成功但验证不足',rejected:'已拒绝'};
async function loadTimeline(){
 try{renderTimeline(await api().get_timeline(100));}catch(e){}}
function renderTimeline(r){
  const st=r.stats&&r.stats.totals;
  const se=document.getElementById('timeline-stats');
  if(se&&st)se.textContent='服务端统计：操作 '+(st.operations||st.executions)+'（无任务 '+(st.taskless_operations||0)+'）· 失败 '+st.failed+' · 未确认 '+st.unconfirmed+' · 待核对 '+st.pending_reconciliation+' · 验证不足 '+(st.success_insufficient_verification||0)+' · 截图 '+st.screenshots+' · 意图操作 '+(st.intent_operations||0)+'（L1 '+(st.intent_l1||0)+'）'+'（电脑记录，非 Agent 自报）';
  const cl=document.getElementById('confirm-list');
  if(cl){const pending=r.confirmations||[];
   cl.innerHTML=pending.length?pending.map(c=>
    '<div class="ev"><span class="etype">待你确认（高风险）'+(c.agent_display_name?' · '+esc(c.agent_display_name):'')+'</span>'+
    '<span class="ecwd">'+esc(c.summary)+' · '+Math.ceil(c.expires_in_seconds)+' 秒内有效'+
    ' <button class="btn small" onclick="decideConfirm(\''+c.id+'\',true)">批准</button>'+
    ' <button class="btn ghost small" onclick="decideConfirm(\''+c.id+'\',false)">拒绝</button></span></div>').join('')
    :'';}
  const el=document.getElementById('timeline-list');
  if(!r.executions.length){el.innerHTML='<div class="ev-empty">暂无执行记录。Agent 操作电脑后会出现在这里。</div>';return;}
  let lastSession=null;
  el.innerHTML=r.executions.map(e=>{
   const t=e.started_at?new Date(e.started_at*1000).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}):'';
   const eff=(e.evidence&&e.evidence.effect_status)||'not_requested';
   const recon=e.reconciliation&&e.reconciliation.state==='needed';
   const btns=recon?' <button class="btn ghost small" onclick="reconcileExec(\''+(e.task_id||'')+'\',\''+e.id+'\',\'confirm\')">确认生效</button>'
    +' <button class="btn ghost small" onclick="reconcileExec(\''+(e.task_id||'')+'\',\''+e.id+'\',\'void\')">作废</button>':'';
   const indent='&nbsp;'.repeat(Math.min(6,(e.depth||0)*3))+(e.depth?'└ ':'');
   let head='';
   if(e.session_id&&e.session_id!==lastSession){lastSession=e.session_id;
    head='<div class="ev"><span class="etype">自动分组（非任务）· '+esc(e.owner_display_name||'')+(e.intent?' · '+esc(e.intent):'')+'</span></div>';}
   const what=e.intent||e.title||e.task_title||'';
   return head+'<div class="ev"><time>'+esc(t)+'</time><span class="etype">'+indent+
    esc(e.owner_display_name||'')+' · '+esc(what)+(e.task_title&&e.task_title!==what?' · 任务：'+esc(e.task_title):'')+(e.task_status?' · '+esc(TL_STATUS[e.task_status]||e.task_status):' · 无任务')+(e.requires_gui?' · 需要桌面':'')+(e.instance_id?' · 实例 '+esc(String(e.instance_id).slice(0,8)):'')+'</span>'+
    '<span class="ecwd">'+esc(e.summary||'')+' · '+esc(e.outcome||'')+
    ' · '+(e.duration_ms!=null?e.duration_ms+'ms':'')+
    (e.retries?' · 重试'+e.retries:'')+' · '+esc(TL_CAT[e.verification_category]||TL_EFFECT[eff]||eff)+
    (recon?' · 待核对':'')+btns+'</span></div>';
  }).join('');
}
function agoText(sec){
 if(sec==null)return'尚未连接';
 if(sec<60)return Math.floor(sec)+' 秒前有请求';
 if(sec<3600)return Math.floor(sec/60)+' 分钟前有请求';
 if(sec<86400)return Math.floor(sec/3600)+' 小时前有请求';
 return Math.floor(sec/86400)+' 天前有请求';}
function agentRow(a,isLegacy){
 const st=a.stats||{};
 const task=a.current_task?('当前任务：'+a.current_task.title):'无进行中任务';
 const lease=a.holds_gui_lease?' · 持 GUI 租约':'';
 const toks=isLegacy?'':(a.tokens||[]).filter(t=>t.active).map(t=>
  esc(t.prefix)+(t.last_used_at?'':'（未使用）')).join('、');
 const name=isLegacy?'旧 Token（共用，身份未验证）':a.display_name;
 const sub=isLegacy
  ?(a.revoked?'已吊销':agoText(a.last_seen_age_seconds)+' · '+task+lease)
  :(a.agent_id+' · '+a.tier+(a.enabled?'':' · 已吊销')+' · '
    +agoText(a.last_seen_age_seconds)+' · '+task+lease
    +(toks?'<br>Token：'+toks:'<br>无可用 Token')
    +'<br>执行 '+(st.executions||0)+' · 失败 '+(st.failed||0)
    +' · 未确认 '+(st.unconfirmed||0)
    +' · GUI 租约 '+(st.gui_lease_acquisitions||0)+' 次');
 const dot=isLegacy?'#b45309':(a.color||'#64748b');
 const btns=isLegacy
  ?(a.revoked?'':'<button class="btn danger small" onclick="askRevokeLegacy()">吊销旧 Token</button>')
  :('<button class="btn primary small" onclick="askRotateAgent(\''+a.agent_id+'\',\''+esc(a.display_name)+'\')">发新 Token 并复制</button>'
   +(a.holds_gui_lease?'<button class="btn ghost small" onclick="forceRelease(\''+a.agent_id+'\')">释放租约</button>':'')
   +(a.enabled?'<button class="btn danger small" onclick="askRevokeAgent(\''+a.agent_id+'\',\''+esc(a.display_name)+'\')">吊销</button>':''));
 return '<div class="row"><div class="row-main"><div class="label">'
  +'<span style="width:9px;height:9px;border-radius:50%;background:'+dot+';display:inline-block"></span>'
  +esc(name)+'</div><div class="sub">'+sub+'</div></div>'
  +'<div class="row-side">'+btns+'</div></div>'
  +(isLegacy?'':identityCard(a));}
function renderAgents(r){
 const el=document.getElementById('agent-list');
 if(!el||!r)return;
 el.innerHTML=(r.agents||[]).map(a=>agentRow(a,false)).join('')
  +agentRow(r.legacy||{},true);}
async function loadAgents(){
 try{renderAgents(await api().get_agents());}catch(e){}}
async function showTokenOnce(token){
 ask('新 Token（只显示这一次）',token,async()=>{
  const r=await api().copy_text(token);
  toast(r.ok?'Token 已复制':'复制失败，请选中上面的文字手动复制',!r.ok);});
 document.getElementById('m-text').className='token-once';
 document.getElementById('m-ok').textContent='再次复制';
 document.getElementById('m-cancel').textContent='关闭';
 const r=await api().copy_text(token);
 toast(r.ok?'Token 已自动复制到剪贴板':'自动复制失败，请选中文字手动复制',!r.ok);}
async function createAgent(){
 const id=document.getElementById('new-agent-id').value.trim();
 const name=document.getElementById('new-agent-name').value.trim();
 const tier=document.getElementById('new-agent-tier').value;
 if(!id){toast('先填 Agent ID',true);return;}
 const r=await api().create_agent(id,name||id,tier);
 if(r.ok){renderAgents(r);showTokenOnce(r.token_once);}
 else toast('创建失败：'+(r.error||''),true);}
function askRotateAgent(id,name){
 ask('给 '+name+' 发新 Token','电脑只存 Token 的哈希，现有 Token 的原文无法查看或复制。发新 Token 后旧的立即失效，这个 Agent 要换上新的才能继续连接。',async()=>{
  const r=await api().rotate_agent(id);
  if(r.ok){renderAgents(r);showTokenOnce(r.token_once);}
  else toast('发放失败：'+(r.error||''),true);});
 document.getElementById('m-ok').textContent='发新 Token 并复制';}
async function rotateAgent(id){
 const r=await api().rotate_agent(id);
 if(r.ok){renderAgents(r);showTokenOnce(r.token_once);}
 else toast('轮换失败：'+(r.error||''),true);}
function askRevokeAgent(id,name){
 ask('吊销 '+name,'该 Agent 的全部 Token 立即失效，GUI 租约释放。之后可用「发新 Token 并复制」重新发一份。',async()=>{
  const r=await api().revoke_agent(id);
  if(r.ok){renderAgents(r);toast('已吊销');}
  else toast('吊销失败',true);});}
async function forceRelease(id){
 const r=await api().force_release_lease(id);
 if(r.ok){renderAgents(r);toast('租约已释放');}}
function askRevokeLegacy(){
 ask('吊销旧 Token','吊销后用旧共用 Token 的请求将返回 401，无法恢复。确认两个 Agent 都已换上自己的 Token 再吊销。',async()=>{
  const r=await api().revoke_legacy();
  if(r.ok){renderAgents(r);refresh();toast('旧 Token 已吊销');}
  else toast('吊销失败',true);});}

const CAP_LABELS={desktop_gui:'桌面 GUI',exec:'执行命令',file_read:'读文件',file_write:'写文件',clipboard:'剪贴板',intent_l1:'意图 L1',intent_l2:'意图 L2',l3_request:'请求 L3 确认',agent_admin:'Agent 管理（监听配置）'};
function identityCard(a){
 const caps=a.capabilities||{};
 const boxes=Object.keys(CAP_LABELS).map(k=>
  '<label class="check" style="padding:3px 0"><input type="checkbox" id="cap-'+a.agent_id+'-'+k+'" '+(caps[k]?'checked':'')+'>'+CAP_LABELS[k]+'</label>').join('');
 const expiry=a.expires_at?a.expires_at.slice(0,16):'';
 return '<details style="padding:0 2px 14px;border-top:1px solid var(--line)">'
  +'<summary style="cursor:pointer;color:var(--blue);font-size:13px;padding:10px 0 4px">身份卡：改名 / 能力 / 到期 / IP 绑定</summary>'
  +'<div style="display:flex;gap:8px;flex-wrap:wrap;padding:8px 0">'
  +'<input id="name-'+a.agent_id+'" class="text-input" style="flex:1;min-width:120px" value="'+esc(a.display_name)+'" placeholder="显示名">'
  +'<select id="tier-'+a.agent_id+'" class="text-input" style="flex:0 0 150px">'
  +'<option value="operate"'+(a.tier==='operate'?' selected':'')+'>operate 可操作</option>'
  +'<option value="readonly"'+(a.tier==='readonly'?' selected':'')+'>readonly 只读</option></select></div>'
  +'<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:0 14px">'+boxes+'</div>'
  +'<div style="display:flex;gap:8px;flex-wrap:wrap;padding:8px 0">'
  +'<input id="expiry-'+a.agent_id+'" type="datetime-local" class="text-input" style="flex:1;min-width:170px" value="'+esc(expiry)+'" title="到期时间（空=不过期）">'
  +'<input id="ips-'+a.agent_id+'" class="text-input" style="flex:1;min-width:170px" value="'+esc((a.allowed_ips||[]).join(' '))+'" placeholder="绑定 IP（空=不限，空格分隔）" spellcheck="false"></div>'
  +'<div style="display:flex;gap:8px"><button class="btn primary small" onclick="saveAgentCard(\''+a.agent_id+'\')">保存身份卡</button>'
  +'<button class="btn danger small" onclick="askDeleteAgent(\''+a.agent_id+'\',\''+esc(a.display_name)+'\')">删除 Agent</button></div>'
  +'<p class="hint">能力勾选是权威：没勾的服务端执行前直接拒绝。身份卡只能在这里改，Agent 自己改不了。改名后气泡、时间线、信箱都显示新名字。</p></details>';
}
async function saveAgentCard(id){
 const caps={};
 Object.keys(CAP_LABELS).forEach(k=>{caps[k]=document.getElementById('cap-'+id+'-'+k).checked;});
 const expiry=document.getElementById('expiry-'+id).value;
 const r=await api().update_agent_card(id,
  document.getElementById('name-'+id).value,
  document.getElementById('tier-'+id).value,caps,
  expiry?new Date(expiry).toISOString():'',
  document.getElementById('ips-'+id).value);
 if(r.ok){renderAgents(r);toast('身份卡已保存');}
 else toast('保存失败：'+(r.error||''),true);}
function askDeleteAgent(id,name){
 ask('删除 '+name,'注册表里这一行和它的 Token 全部删除，无法恢复。一般停用用「吊销」就够，删除只用于测试/临时 Agent。',async()=>{
  const r=await api().delete_agent(id);
  if(r.ok){renderAgents(r);toast('已删除');}
  else toast('删除失败',true);});}
const MAIL_TYPE={note:'留言',request:'请求',handover:'交接',blocked:'阻塞',done:'完成'};
const MAIL_STATUS={open:'未读',acked:'已读',resolved:'已解决'};
async function loadMailbox(){
 try{renderMailbox(await api().get_mailbox());}catch(e){}}
function renderMailbox(r){
 const sel=document.getElementById('mail-to');
 if(sel&&r.agents)sel.innerHTML=r.agents.map(a=>
  '<option value="'+esc(a.agent_id)+'">'+esc(a.display_name)+'</option>').join('')
  +'<option value="all">全部 Agent</option>';
 const el=document.getElementById('mail-list');
 if(!el)return;
 el.innerHTML=(r.messages||[]).length?r.messages.map(m=>{
  const t=m.created_at?new Date(m.created_at).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}):'';
  const read=Object.keys(m.read_by||{}).length?'已读':'未读';
  const deleg=m.delegation?' · 委派子任务 '+esc(m.delegation.state||''):'';
  const btn=m.status!=='resolved'?' <button class="btn ghost small" onclick="resolveMail(\''+m.id+'\')">标已解决</button>':'';
  return '<div class="ev" style="align-items:flex-start"><time>'+esc(t)+'</time>'
   +'<span class="etype">'+esc(m.from_display_name)+' → '+esc(m.to_display_name)
   +' · '+esc(MAIL_TYPE[m.type]||m.type)+'</span>'
   +'<span class="ecwd" style="white-space:normal">'+esc(m.body)
   +'<br><span style="color:var(--faint)">'+esc(MAIL_STATUS[m.status]||m.status)
   +' · '+read+(m.redacted?' · 含疑似密钥已打码':'')+deleg+'</span>'+btn+'</span></div>';
 }).join(''):'<div class="ev-empty">暂无留言。Agent 之间用信箱协调，你在这里能看到全部。</div>';}
async function ownerSendMail(){
 const to=document.getElementById('mail-to').value;
 const body=document.getElementById('mail-body').value.trim();
 if(!body){toast('先写内容',true);return;}
 const r=await api().owner_send_mail(to,body,'note');
 if(r.ok){document.getElementById('mail-body').value='';renderMailbox(r);toast('已存入信箱');}
 else toast('发送失败：'+(r.error||''),true);}
async function resolveMail(id){
 const r=await api().resolve_mail(id);
 if(r.ok)renderMailbox(r);}
async function loadHomeEvents(){
 try{
  const r=await api().get_recent_events(5);
  document.getElementById('home-events').innerHTML=r.events.length
   ?r.events.map(evRow).join('')
   :'<div class="ev-empty">暂无事件。开启监听后，软件完成任务会出现在这里。</div>';
 }catch(e){}}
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
function ask(title,text,cb){document.getElementById('m-ok').textContent='确定';
 document.getElementById('m-cancel').textContent='取消';
 document.getElementById('m-text').className='';
 document.getElementById('m-title').textContent=title;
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
 setText('m-version','v'+s.version);
 isRunning=s.running;
 upBase=(s.running&&s.uptime_seconds!=null)?s.uptime_seconds:null;
 upAt=Date.now();tickUptime();
 document.getElementById('btn-start').disabled=busy||s.running;
 document.getElementById('btn-stop').disabled=busy||!s.running;
 document.getElementById('btn-restart').disabled=busy||!s.running;
 setChecked('autostart',s.autostart);
 autoUpdate=!!s.auto_update_check;
 setChecked('auto-update',s.auto_update_check);
 setChecked('ov-glow',s.overlay_glow);
 const host=document.getElementById('host');
 if(document.activeElement!==host&&host.value!==s.host)
  host.value=s.host;
 setChecked('ov-badge',s.overlay_badge);
 setChecked('ov-takeover',s.takeover_pause);
 setChecked('ov-resume-req',s.resume_request);
 setText('token',s.token_masked);
 const copyBtn=document.getElementById('btn-copy-token');
 copyBtn.disabled=!!s.legacy_token_mode;
 copyBtn.textContent=s.legacy_token_mode?'原文已删除，不可复制':'复制';
 copyBtn.title=s.legacy_token_mode
  ?'旧 Token 只存哈希、原文已删除；各 Agent 的 Token 在 Agent 页发放':'复制旧 Token';
 const ips=document.getElementById('ips');
 const ipsText=s.allowed_ips.join('\n');
 if(document.activeElement!==ips&&ips.value!==ipsText)
  ips.value=ipsText;
}
async function refresh(){if(busy||document.hidden)return;
 try{apply(await api().get_state());}catch(e){}
 if(document.getElementById('page-home').classList.contains('active'))
  loadHomeEvents();}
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
async function decideConfirm(id,approve){
 const r=await api().decide_confirmation(id,approve);
 if(r.ok){renderTimeline(r);toast(approve?'已批准，Agent 可执行这一次':'已拒绝');}
 else toast('操作失败'+(r.error?'：'+r.error:''),true);}
async function reconcileExec(taskId,execId,action){
 const r=await api().reconcile_execution(taskId,execId,action);
 if(r.ok){renderTimeline(r);toast(action==='confirm'?'已确认生效':'已作废');}
 else toast('操作失败'+(r.error?'：'+r.error:''),true);}
async function setAutoUpdate(el){const r=await api().set_auto_update(el.checked);
 if(r.ok){autoUpdate=el.checked;
  toast(el.checked?'已开启自动检查更新':'已关闭自动检查更新');}
 else{el.checked=!el.checked;toast('设置失败',true);}}
async function copyToken(){try{const r=await api().copy_token();
 toast(r.ok?'Token 已复制':'复制失败',!r.ok);}
 catch(e){toast('复制失败',true);}}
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
  const m=t.match(/(DEBUG|INFO|WARNING|ERROR|CRITICAL)/);
  const d=document.createElement('div');
  d.className='ln'+(m?' lv-'+m[1]:'');d.textContent=t;return d.outerHTML;
 }).join(''):'<div class="empty">没有匹配的日志</div>';
 document.getElementById('log-count').textContent=
  all.length+' / '+logLines.length+' 行'+
  (all.length>rows.length?'（显示最后 '+rows.length+' 行）':'');
 e.scrollTop=e.scrollHeight;}
async function exportKit(){const r=await api().export_agentkit();
 toast(r.ok?'已导出到桌面，拖给 Agent 即可':'导出失败');}
async function loadLog(){const t=await api().get_log();
 logLines=t?t.split(/\r?\n/).filter(x=>x.trim()):[];renderLog();}
/* update check */
function updStateText(r){
 if(!r)return'检查更新';
 if(!r.ok)return r.latest?'检查失败，点击重试':'检查更新';
 if(r.update_available)return'有新版本 v'+r.latest;
 return'已是最新';
}
function renderUpdate(r,manual){
 upd=r;
 setText('upd-state',updStateText(r));
 setText('about-upd-state',r&&r.ok
  ?(r.update_available?'有新版本 v'+r.latest:'已是最新版本'):'');
 const show=r&&r.ok&&r.update_available&&(!r.skipped||manual)
  &&!updDismissed;
 const banner=document.getElementById('upd-banner');
 banner.classList.toggle('show',!!show);
 if(show){
  setText('upd-title','有新版本 v'+r.latest);
  setText('upd-notes',r.notes||'');
 }
}
async function checkUpdate(manual){
 if(manual){updDismissed=false;
  setText('upd-state','检查中…');setText('about-upd-state','检查中…');}
 let r=null;
 try{r=await api().check_update(!!manual);}catch(e){}
 if(!r){if(manual)toast('检查更新失败',true);return;}
 renderUpdate(r,manual);
 if(manual){
  if(!r.ok)toast('检查更新失败'+(r.error?'：'+r.error:''),true);
  else if(!r.update_available)toast('已是最新版本');
  else goPage('home');
 }
}
async function skipUpdate(){
 if(!upd)return;
 await api().skip_update(upd.latest);
 upd.skipped=true;
 document.getElementById('upd-banner').classList.remove('show');
 toast('已跳过 v'+upd.latest+'，手动检查更新仍会提示');
}
function dismissUpdate(){
 updDismissed=true;
 document.getElementById('upd-banner').classList.remove('show');
}
async function downloadUpdate(){
 if(updDownloading)return;
 updDownloading=true;
 const actions=document.getElementById('upd-actions');
 const prog=document.getElementById('upd-progress');
 actions.style.display='none';prog.style.display='block';
 setText('upd-progress-text','正在下载…');
 const bar=document.querySelector('#upd-bar i');
 bar.style.width='0';
 const timer=setInterval(async()=>{
  try{const p=await api().get_update_progress();
   if(p.state==='downloading'&&p.total>0){
    const pct=Math.min(100,Math.round(p.done/p.total*100));
    bar.style.width=pct+'%';
    setText('upd-progress-text','正在下载… '+pct+'%');
   }}catch(e){}
 },400);
 let r=null;
 try{r=await api().download_update();}catch(e){r={ok:false,error:String(e)};}
 clearInterval(timer);updDownloading=false;
 if(r&&r.ok){
  bar.style.width='100%';
  setText('upd-progress-text','下载完成，安装程序已启动，按提示完成安装即可（可能需要先关闭 FastMesh）。');
  toast('安装程序已启动');
 }else{
  prog.style.display='none';actions.style.display='flex';
  toast('下载失败'+(r&&r.error?'：'+r.error:''),true);
 }
}
window.addEventListener('pywebviewready',async()=>{
 await refresh();loadHomeEvents();
 setInterval(refresh,5000);setInterval(tickUptime,1000);
 if(autoUpdate)checkUpdate(false);
 else setText('upd-state','检查更新');
});
document.addEventListener('visibilitychange',()=>{
 if(!document.hidden){refresh();tickUptime();}});
</script></body></html>"""

for _name, _svg in _ICONS.items():
    PANEL_HTML = PANEL_HTML.replace(f"__ICON_{_name}__", _svg)

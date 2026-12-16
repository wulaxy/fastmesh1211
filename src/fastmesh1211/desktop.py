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

# Panel event labels (0.10.41 human redesign): raw hook types like
# "trae.task_stop" and full cwd paths read as garble on the
# overview. The panel shows 谁的什么事 + folder name only.
_EVENT_LABELS = {
    "trae.task_stop": "Trae 任务完成",
    "trae.notification": "Trae 通知",
    "claude.task_stop": "Claude 任务完成",
    "claude.notification": "Claude 通知",
    "codex.task_stop": "Codex 任务完成",
    "codex.notification": "Codex 通知",
    "cursor.task_stop": "Cursor 任务完成",
    "cursor.notification": "Cursor 通知",
    "workbuddy.task_stop": "WorkBuddy 任务完成",
    "workbuddy.notification": "WorkBuddy 通知",
    "minimax.task_stop": "MiniMax 任务完成",
    "minimax.notification": "MiniMax 等待批准",
    "opencode.session_idle": "OpenCode 任务完成",
    "opencode.session_error": "OpenCode 会话出错",
}
_EVENT_SOURCES = {
    "trae": "Trae", "claude": "Claude", "codex": "Codex",
    "cursor": "Cursor", "workbuddy": "WorkBuddy",
    "minimax": "MiniMax", "opencode": "OpenCode",
}
_NOTIFICATION_LABELS = {
    "permission_prompt": "等待批准",
    "idle_prompt": "等待输入",
    "auth_success": "登录成功",
    "elicitation_dialog": "等待回答",
}


def human_event(event: dict) -> dict:
    """One listener event as the owner reads it: label + folder
    name, never the raw type string or a full path."""
    etype = str(event.get("type") or "")
    payload = event.get("payload") or {}
    label = _EVENT_LABELS.get(etype)
    if not label:
        source, _, rest = etype.partition(".")
        name = _EVENT_SOURCES.get(source, source or "软件")
        label = name + (" 有新通知" if "notif" in rest
                        else " 有新事件")
    note = _NOTIFICATION_LABELS.get(
        str(payload.get("notification_type") or ""), "")
    if note and note not in label:
        label = f"{label} · {note}"
    cwd = str(event.get("cwd") or "").replace("\\", "/")
    folder = cwd.rstrip("/").rsplit("/", 1)[-1] if cwd else ""
    if folder and not any(ch.isalnum() for ch in folder):
        folder = ""  # garbled cwd from a hook ("???") reads as noise
    return {"id": event.get("id"), "ts": event.get("ts"),
            "label": label, "folder": folder}


def dedupe_events(rows: list[dict]) -> list[dict]:
    """Collapse consecutive identical events (hook double-fire)
    into one row with a count."""
    out: list[dict] = []
    for row in rows:
        if out and out[-1]["label"] == row["label"] \
                and out[-1]["folder"] == row["folder"]:
            out[-1]["count"] = out[-1].get("count", 1) + 1
            out[-1]["ids"].append(row.get("id"))
        else:
            out.append({**row, "count": 1, "ids": [row.get("id")]})
    return out
def reconcile_reason_human(op: dict) -> str:
    """Why this operation needs a human look, in owner words."""
    reason = str((op.get("reconciliation") or {}).get("reason")
                 or "")
    effect = str((op.get("evidence") or {}).get("effect_status")
                 or "")
    if "interrupted" in reason or op.get("outcome") == \
            "interrupted":
        return "这步被打断了，没跑完，结果未知"
    if "unknown" in reason and "verification" not in reason:
        return "服务当时中断或重启，这步结果没记下来"
    if effect == "violated" or "violated" in reason:
        return "做完检查发现，效果和预期对不上"
    if effect == "not_confirmed" or "not_confirmed" in reason:
        return "做完检查没确认到预期效果"
    return "没法确认这步到底生效没有"


def reconcile_check_what(op: dict) -> str:
    """What the owner should look at, concretely."""
    kind=str(op.get("kind") or ""); title=str(op.get("title") or "")
    target=str(op.get("target") or "")
    blob=kind+" "+title
    if "exec" in blob or "命令" in blob:
        return f"请看这条命令的结果现在对不对：{target}" if target else "请看这条命令该产生的效果现在有没有"
    if "file" in blob or "文件" in blob or "写入" in blob or "上传" in blob:
        return f"请看这个文件现在是不是该有的样子：{target}" if target else "请看相关文件现在是不是该有的样子"
    if "click" in blob or "点击" in blob or "type" in blob or "输入" in blob or "gui" in blob.lower():
        return f"请看界面现在是不是操作后的样子：{target}" if target else "请看界面现在是不是操作后的样子"
    if target:
        return f"请看它现在是不是该有的样子：{target}"
    return "请看这步该产生的效果现在有没有"


def reconcile_row(op: dict) -> dict:
    """One pending-reconciliation item as the owner reads it:
    who did what to what, when, and why it is uncertain.
    Old records without a stored target say so honestly."""
    return {
        "id": op.get("id"),
        "task_id": op.get("task_id") or "",
        "agent": op.get("owner_display_name") or "Agent",
        "title": op.get("title") or "操作",
        "target": op.get("target") or "",
        "intent": op.get("intent") or "",
        "task_title": op.get("task_title") or "",
        "started_at": op.get("started_at"),
        "reason": reconcile_reason_human(op),
        "check_what": reconcile_check_what(op),
    }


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
    """JS bridge (local panel only; no HTTP route exposes it)."""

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
                        "allowed_ips": sorted(settings.allowed_ips),
            "exchange_dir": str(self._exchange_dir()),
        }

    def start_service(self) -> dict:
        getattr(self._app, "set_expected_running", lambda e: None)(True)
        result = control.start_service_detailed(settings)
        self._app.invalidate_status()
        return {**self.get_state(), "ok": result["ok"],
                "error": result.get("error")}

    def stop_service(self) -> dict:
        getattr(self._app, "set_expected_running", lambda e: None)(False)
        result = control.stop_service_detailed(settings)
        self._app.invalidate_status()
        return {**self.get_state(), "ok": result["ok"],
                "error": result.get("error")}

    def restart_service(self) -> dict:
        getattr(self._app, "set_expected_running", lambda e: None)(True)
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

    def save_host(self, host: str) -> dict:
        host = (host or "").strip()
        if not host:
            return {"ok": False, "error": "监听地址不能为空"}
        settings.host = host
        control.save_config(settings, {"host": host})
        return {"ok": True, "host": host,
                "running": bool(self._app.status.get("running"))}

    def save_network(self, host: str, ips_text: str) -> dict:
        """设置页唯一保存按钮: listen address + allowlist together,
        validated before either is written."""
        host = (host or "").strip()
        if not host:
            return {"ok": False, "error": "监听地址不能为空"}
        try:
            ips = control.validate_allowed_ips(ips_text or "")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        settings.host = host
        control.save_allowed_ips(settings, ips)
        control.save_config(settings, {"host": host})
        return {"ok": True, "host": host, "allowed_ips": ips,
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

        recent = dedupe_events([
            human_event(e) for e in
            events.read_recent(settings.data_dir, limit=30)])
        # Adapter rows deduped by id (registry + detection merge
        # must never show the same software twice).
        seen, rows = set(), []
        for row in adapters.list_adapters():
            if row.get("id") in seen:
                continue
            seen.add(row.get("id"))
            rows.append(row)
        return {"adapters": rows, "events": recent}

    def set_listener(self, adapter_id: str, enabled: bool) -> dict:
        from . import adapters

        try:
            result = adapters.set_adapter(adapter_id, bool(enabled))
        except KeyError:
            return {"ok": False, "error": f"未知适配器：{adapter_id}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {**result, **self.get_listeners()}

    def _exchange_dir(self):
        from .config import current_exchange_dir
        return current_exchange_dir(settings)

    def pick_exchange_folder(self) -> dict:
        window = getattr(self._app, "window", None)
        if window is None:
            return {"ok": False, "error": "面板窗口不在"}
        try:
            import webview
            picked = window.create_file_dialog(
                webview.FOLDER_DIALOG,
                directory=str(self._exchange_dir()))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if not picked:
            return {"ok": False, "cancelled": True}
        path = picked[0] if isinstance(
            picked, (list, tuple)) else picked
        return {"ok": True, "path": str(path)}

    def save_exchange_dir(self, path: str) -> dict:
        raw = str(path or "").strip()
        if not raw:
            return {"ok": False, "error": "路径不能为空"}
        target = Path(raw).expanduser()
        if not target.is_absolute():
            return {"ok": False, "error": "请填完整路径"}
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"建不了这个文件夹：{exc}"}
        settings.exchange_dir = target
        control.save_config(settings,
                            {"exchange_dir": str(target)})
        return {"ok": True, "exchange_dir": str(target)}

    def get_overview(self) -> dict:
        """概览一屏 + 导航徽标: who is doing what, what needs the
        owner (approve / reconcile / unread), nothing else."""
        from .agents import AgentStore, PresenceStore, agent_summaries
        from .intent import ConfirmationStore
        from .mailbox import MailboxStore
        from .protocol import ProtocolStore
        protocol = ProtocolStore(data_dir=settings.data_dir,
                                 restart_honesty=False)
        store = AgentStore(data_dir=settings.data_dir)
        presence = PresenceStore(data_dir=settings.data_dir)
        summary = agent_summaries(
            store, presence, tasks=protocol.list_tasks(100),
            lease=presence.snapshot().get("lease"))
        doing = []
        for row in summary["agents"]:
            act = protocol.derived_activity(row["agent_id"])
            doing.append({
                "agent_id": row["agent_id"],
                "display_name": row["display_name"],
                "color": row.get("color"),
                "enabled": row.get("enabled", True),
                "last_seen_age_seconds":
                    row.get("last_seen_age_seconds"),
                "current_task": row.get("current_task"),
                "holds_gui_lease": row.get("holds_gui_lease"),
                "activity": act,
            })
        confirmations = ConfirmationStore(
            data_dir=settings.data_dir).list_pending()
        reconcile = [reconcile_row(o)
                     for o in protocol.pending_reconciliation()]
        from .device import DevicePendingStore
        device_pending = DevicePendingStore(
            data_dir=settings.data_dir).list_pending()
        messages = MailboxStore(
            data_dir=settings.data_dir).list_all(200)
        unread = [m for m in messages
                  if m.get("status") == "open"
                  and not (m.get("read_by") or {})]
        return {
            "doing": doing,
            "confirmations": confirmations,
            "reconcile": reconcile,
            "reconcile_count": len(reconcile),
            "unread_count": len(unread),
            "unread": unread[:3],
            "device_pending": device_pending,
            "badges": {
                "mailbox": len(unread),
                "timeline": len(confirmations) + len(reconcile),
                "agents": len(device_pending),
            },
        }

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
        an agent cannot approve its own high-risk action.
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
        """Agent registry + presence facts for the panel page."""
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
        # Virtual clipboard: redacted preview only, full text
        # never crosses this bridge.
        from .vclipboard import VirtualClipboardStore
        vc = VirtualClipboardStore(data_dir=settings.data_dir)
        for row in summary["agents"]:
            row["virtual_clipboard"] = vc.preview(row["agent_id"])
        # Device binding (0.10.46): pending requests (service-
        # written file, read-only here), bindings, rejections.
        from .device import DevicePendingStore
        # Imported SSH public keys per agent (panel-only; the
        # authorized_keys file is never exposed over HTTP).
        try:
            from .sshkeys import list_keys
            by_agent: dict[str, list] = {}
            for key in list_keys():
                by_agent.setdefault(key["agent_id"], []).append(key)
        except Exception:
            by_agent = {}
        for row in summary["agents"]:
            row["ssh_keys"] = by_agent.get(row["agent_id"], [])
        summary["device_pending"] = DevicePendingStore(
            data_dir=settings.data_dir).list_pending()
        summary["device_bindings"] = store.list_device_bindings()
        summary["device_rejected"] = store.list_device_rejected()
        return {"ok": True, **summary}

    def approve_device(self, ip: str, agent_id: str,
                       device_name: str = "") -> dict:
        """Owner approval: bind this overlay device to an existing
        agent; its identity-card capabilities govern from now on."""
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        try:
            binding = store.bind_device(str(ip), str(agent_id),
                                        str(device_name or ""))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "binding": binding, **self.get_agents()}

    def approve_device_new(self, ip: str, agent_id: str,
                           display_name: str, tier: str = "operate",
                           capabilities: dict | None = None,
                           device_name: str = "") -> dict:
        """Approve + create the identity in one owner action
        (capabilities ticked here); the bound device itself is
        the credential."""
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        try:
            agent = store.create_agent(
                agent_id, display_name, tier,
                capabilities=capabilities or None)
            binding = store.bind_device(
                str(ip), agent["agent_id"],
                str(device_name or ""))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "agent": agent, "binding": binding,
                **self.get_agents()}

    def reject_device(self, ip: str,
                      device_name: str = "") -> dict:
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        try:
            store.reject_device(str(ip), str(device_name or ""))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, **self.get_agents()}

    def unbind_device(self, ip: str) -> dict:
        """Revoke one device binding; that device has no access
        until a fresh request is approved."""
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        if not store.unbind_device(str(ip)):
            return {"ok": False, "error": "binding not found"}
        return {"ok": True, **self.get_agents()}

    def clear_device_rejection(self, ip: str) -> dict:
        from .agents import AgentStore
        store = AgentStore(data_dir=settings.data_dir)
        if not store.clear_device_rejection(str(ip)):
            return {"ok": False, "error": "rejection not found"}
        return {"ok": True, **self.get_agents()}

    def import_ssh_key(self, agent_id: str,
                       pubkey: str) -> dict:
        """Owner-panel only (no HTTP route): import an agent's
        SSH public key into administrators_authorized_keys."""
        from .sshkeys import import_key
        try:
            key = import_key(str(agent_id), str(pubkey or ""))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "key": key, **self.get_agents()}

    def remove_ssh_key(self, agent_id: str,
                       fingerprint: str) -> dict:
        """Owner-panel only: remove one imported SSH key."""
        from .sshkeys import remove_key
        try:
            removed = remove_key(str(agent_id),
                                 str(fingerprint or ""))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if not removed:
            return {"ok": False, "error": "没找到这把已导入的公钥"}
        return {"ok": True, **self.get_agents()}

    def clear_virtual_clipboard(self, agent_id: str) -> dict:
        from .vclipboard import VirtualClipboardStore
        VirtualClipboardStore(
            data_dir=settings.data_dir).clear(str(agent_id))
        return {"ok": True, **self.get_agents()}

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

    def export_mailbox_md(self) -> dict:
        """Owner-triggered one-time md snapshot (0.10.42):
        non-authoritative, redacted, save dialog picks the
        location (Desktop fallback). Editing the file changes
        nothing server-side."""
        from datetime import datetime

        from .mailbox import MailboxStore, export_markdown
        store = MailboxStore(data_dir=settings.data_dir)
        messages = list(reversed(store.list_all(1000)))
        text = export_markdown(messages)
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        filename = f"FastMesh-信箱导出-{stamp}.md"
        path = None
        window = getattr(self._app, "window", None)
        if window is not None:
            try:
                import webview
                picked = window.create_file_dialog(
                    webview.SAVE_DIALOG,
                    directory=str(Path.home() / "Desktop"),
                    save_filename=filename,
                    file_types=("Markdown (*.md)",))
                if picked:
                    path = Path(picked[0] if isinstance(
                        picked, (list, tuple)) else picked)
                else:
                    return {"ok": False, "cancelled": True}
            except Exception:
                path = None
        if path is None:
            path = Path.home() / "Desktop" / filename
        try:
            path.write_text(text, encoding="utf-8")
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": str(path),
                "count": len(messages)}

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
        """Write FastMesh-AgentKit.zip into the exchange folder
        (设置里可自定义) for another agent: skills/docs/install
        only, no secrets,
        no connection config, no real IP. The agent then requests
        device binding and the owner approves it in this panel."""
        import zipfile
        roots = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
        roots.append(Path(__file__).resolve().parents[2])
        files = {
            "README-接入说明.md": "agentkit/README.md",
            "SKILL.md": "skills/SKILL.md",
            "docs/AGENTS.md": "docs/AGENTS.md",
            "docs/API.md": "docs/API.md",
            "mcp_server.py": "src/fastmesh1211/mcp_server.py",
            "client.py": "src/fastmesh1211/client.py",
            "AGENTS.md": "AGENTS.md",
            "START-HERE.md": "agentkit/START-HERE.md",
            "CONNECT.md": "agentkit/CONNECT.md",
            "install.py": "agentkit/install.py",
                    }
        out_dir = self._exchange_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "FastMesh-AgentKit.zip"
        try:
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                # Manifest version always matches this service build;
                # a static file in the repo lags behind releases.
                import json as _json
                manifest = {"name": "FastMesh-AgentKit",
                            "version": __version__,
                            "min_service_version": __version__,
                            "skills": ["fastmesh-setup",
                                       "fastmesh-desktop",
                                       "fastmesh-host-io"],
                            "mcp_core_budget_bytes": 6500}
                z.writestr("FastMesh-AgentKit/manifest.json",
                           _json.dumps(manifest, ensure_ascii=False,
                                       indent=1) + "\n")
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
                            if f.is_file() and f.parent != sk:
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

    def close_task(self, task_id: str) -> dict:
        """Owner closes a task from the panel (any agent's, or a
        historical one no agent can close over HTTP)."""
        from .protocol import ProtocolStore
        store = ProtocolStore(data_dir=settings.data_dir,
                              restart_honesty=False)
        try:
            task = store.owner_close_task(str(task_id))
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            msg = detail.get("instruction") if isinstance(
                detail, dict) else None
            return {"ok": False, "error": msg or str(detail or exc)}
        if task is None:
            return {"ok": False, "error": "任务不存在"}
        return {"ok": True, "task": task,
                **self.get_timeline(100)}

    def cleanup_timeline(self, older_than_seconds: float) -> dict:
        """Owner-panel only (no HTTP route): delete timeline
        records older than the chosen age. Running and
        pending-reconciliation records are kept."""
        import time

        from .protocol import ProtocolStore
        try:
            age = float(older_than_seconds)
        except (TypeError, ValueError):
            return {"ok": False, "error": "时间范围不对"}
        if age < 0:
            return {"ok": False, "error": "时间范围不对"}
        store = ProtocolStore(data_dir=settings.data_dir,
                              restart_honesty=False)
        result = store.delete_operations_before(time.time() - age)
        return {"ok": True, **result, **self.get_timeline(100)}

    def delete_timeline(self, operation_ids=None,
                        clear_all: bool = False) -> dict:
        """Owner-panel only: delete selected timeline records
        (or all). Running/pending-reconciliation are kept."""
        from .protocol import ProtocolStore
        store = ProtocolStore(data_dir=settings.data_dir,
                              restart_honesty=False)
        result = store.delete_operations(
            list(operation_ids or []), clear_all=bool(clear_all))
        return {"ok": True, **result, **self.get_timeline(100)}

    def delete_mail(self, message_ids) -> dict:
        """Owner-panel only: delete mailbox messages by id."""
        from .mailbox import MailboxStore
        store = MailboxStore(data_dir=settings.data_dir)
        deleted = store.delete_messages(list(message_ids or []))
        return {"ok": True, "deleted": deleted,
                **self.get_mailbox()}

    def delete_events(self, event_ids=None,
                      clear_all: bool = False) -> dict:
        """Owner-panel only: delete listener events."""
        from . import events
        deleted = events.delete_events(
            settings.data_dir, list(event_ids or []),
            clear_all=bool(clear_all))
        return {"ok": True, "deleted": deleted,
                **self.get_listeners()}

    def clear_logs(self) -> dict:
        """Owner-panel only: clear log files."""
        return control.clear_logs(settings)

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

        recent = dedupe_events([
            human_event(e) for e in events.read_recent(
                settings.data_dir, limit=int(limit))])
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
        self.watchdog = control.ServiceWatchdog()
        self._reviving = False
        self._config_mtime: float | None = None
        self._titlebar_styled = False
        self._icon_handles: dict[int, int] = {}

    def set_expected_running(self, expected: bool) -> None:
        watchdog = getattr(self, "watchdog", None)
        if watchdog is not None:
            watchdog.set_expected(expected)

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
            fresh = load_settings()
            settings.host, settings.port = fresh.host, fresh.port
            settings.allowed_ips = fresh.allowed_ips
            settings.overlay_glow = fresh.overlay_glow
            settings.overlay_badge = fresh.overlay_badge
            settings.takeover_pause = fresh.takeover_pause
            settings.resume_request = fresh.resume_request
            settings.auto_update_check = fresh.auto_update_check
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
        self.watchdog.set_expected(True)
        if not control.probe_health(settings):
            control.start_service(settings)
            control.wait_healthy(settings, timeout=30)

    def _revive_service(self) -> None:
        """Watchdog restart: log what the corpse looked like, kill a
        hung-but-alive service process, start a fresh one."""
        import time

        if self._reviving:
            return
        self._reviving = True
        try:
            state = control.read_state(settings) or {}
            pid = state.get("pid")
            alive = control.pid_alive(pid if isinstance(pid, int) else None)
            heartbeat_age = time.time() - float(
                control.read_control_state(settings).get("updated_at") or 0)
            logger.error(
                "service not responding (pid=%s alive=%s "
                "heartbeat_age=%.0fs); tray reviving it",
                pid, alive, heartbeat_age)
            # Stop first: a hung process still holds the port, and a
            # fresh start would just fail to bind (seen 2026-12-16).
            control.stop_service_detailed(settings)
            result = control.start_service_detailed(settings, timeout=30)
            if result["ok"]:
                logger.info("service revived by tray, pid=%s",
                            result.get("pid"))
                self.tray.notify("FastMesh", "后台服务已自动恢复。")
            else:
                logger.error("tray revival failed: %s",
                             result.get("error"))
            self.set_status(control.service_status(settings))
        except Exception:
            logger.exception("tray revival failed")
        finally:
            self._reviving = False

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
        self.watchdog.set_expected(False)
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
                            self.watchdog.set_expected(False)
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
                    status = control.service_status(settings)
                    self.set_status(status)
                    self._style_titlebar()
                    if not self.exiting and self.watchdog.observe(
                            bool(status.get("running")), now):
                        threading.Thread(
                            target=self._revive_service,
                            daemon=True).start()
                    elif self.watchdog.gave_up and not status.get("running"):
                        logger.error(
                            "service revival gave up after repeated "
                            "failures; manual start needed")
                        self.watchdog.gave_up = False
                        self.watchdog.set_expected(False)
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
# docs/THIRD_PARTY_NOTICES.md. Inline SVG, stroke=currentColor.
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
    "users": _icon('<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/>'
                   '<circle cx="9" cy="7" r="4"/>'
                   '<path d="M22 21v-2a4 4 0 0 0-3-3.87"/>'
                   '<path d="M16 3.13a4 4 0 0 1 0 7.75"/>'),
    "history": _icon('<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>'
                     '<path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>'),
    "mail": _icon('<rect x="2" y="4" width="20" height="16" rx="2"/>'
                  '<path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>'),
    "radio": _icon('<path d="M4.9 19.1C1 15.2 1 8.8 4.9 4.9"/>'
                   '<path d="M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5"/>'
                   '<circle cx="12" cy="12" r="2"/>'
                   '<path d="M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5"/>'
                   '<path d="M19.1 4.9C23 8.8 23 15.1 19.1 19"/>'),
    "filetext": _icon('<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
                      '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>'
                      '<path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>'),
    "alert": _icon('<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/>'
                   '<path d="M12 9v4"/><path d="M12 17h.01"/>'),
    "check": _icon('<path d="M20 6 9 17l-5-5"/>'),
    "bell": _icon('<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/>'
                  '<path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>'),
}

PANEL_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>FastMesh</title>
<style>
/* FastMesh panel — one control system, blue-white and quiet.
   Reference feel (inspiration only): Uptime Kuma status pills and
   sidebar, Syncthing/CasaOS clean lists, Linear/Radix neutral
   surfaces — soft tinted status, hairline borders, tabular
   numbers, one focus ring.  Every button / select / input /
   segmented filter is the same box: 32px tall, 7px radius, 1px
   border, 13px type.  Emphasis comes from fill, never size. */
:root{--paper:#f4f7fb;--surface:#fff;--ink:#0f172a;--body:#3b4a5f;
 --muted:#64748b;--faint:#94a3b8;--line:#e3eaf2;--line-soft:#edf2f8;
 --ctl-line:#c6d3e3;--blue:#2563eb;--blue-dark:#1d4ed8;
 --ice:#eff6ff;--hover:#f1f6fd;--active:#e1ecfd;
 --green:#15803d;--green-soft:#f0fdf4;--green-line:#bbf7d0;
 --red:#dc2626;--red-soft:#fef2f2;--red-line:#fecaca;
 --amber:#b45309;--amber-soft:#fffbeb;--amber-line:#fde68a;
 --ring:0 0 0 3px rgba(37,99,235,.16);
 --shadow:0 1px 2px rgba(15,42,80,.04),
  0 10px 28px -20px rgba(15,42,80,.22);
 --ctl-h:32px;--ctl-r:7px}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"Microsoft YaHei UI","Segoe UI",system-ui,sans-serif;
 background:var(--paper);color:var(--ink);display:flex;height:100vh;
 overflow:hidden;font-size:14px;line-height:1.45;
 -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
::-webkit-scrollbar{width:12px;height:12px}
::-webkit-scrollbar-thumb{background:#c3d0df;border-radius:6px;
 border:4px solid transparent;background-clip:padding-box}
::-webkit-scrollbar-thumb:hover{background:#9db2c8;
 border:4px solid transparent;background-clip:padding-box}
::-webkit-scrollbar-corner{background:transparent}
::placeholder{color:var(--faint)}
::-webkit-scrollbar-track{background:transparent}
button,select,input,textarea{font:inherit}
:focus-visible{outline:2px solid var(--blue);outline-offset:1px}
.spacer{flex:1}
.muted{color:var(--muted)}
/* ---------- the one control box ---------- */
.btn,select.ctl,input.ctl,.text-input,.mail-search,.logbar input,
.logbar select,.compose select,.tl-filters select{
 height:var(--ctl-h);border:1px solid var(--ctl-line);
 border-radius:var(--ctl-r);background:var(--surface);color:var(--ink);
 font-size:13px;font-weight:550;padding:0 12px;outline:none}
.btn{display:inline-flex;align-items:center;justify-content:center;
 gap:6px;cursor:pointer;white-space:nowrap;
 box-shadow:0 1px 1px rgba(15,42,80,.04);
 transition:background .12s,border-color .12s,color .12s,
  box-shadow .12s}
.btn svg{width:15px;height:15px;flex-shrink:0}
.btn:hover:not(:disabled){background:var(--hover);
 border-color:#a9c8f8}
.btn:active:not(:disabled){background:var(--active)}
.btn.primary{background:var(--blue);border-color:var(--blue);color:#fff;
 box-shadow:0 1px 2px rgba(37,99,235,.28),
  inset 0 1px 0 rgba(255,255,255,.16)}
.btn.primary:hover:not(:disabled){background:var(--blue-dark);
 border-color:var(--blue-dark)}
.btn.primary:active:not(:disabled){background:var(--blue-dark)}
.btn.danger{color:var(--red);border-color:#fecaca}
.btn.danger:hover:not(:disabled){background:var(--red-soft);
 border-color:#fca5a5}
.btn.danger-solid{background:var(--red);border-color:var(--red);color:#fff}
.btn.danger-solid:hover:not(:disabled){background:#b91c1c;
 border-color:#b91c1c}
.btn.ghost{border-color:transparent;background:transparent;
 color:var(--body);box-shadow:none}
.btn.ghost:hover:not(:disabled){background:#e7eef7;border-color:transparent}
.btn.ghost.danger{color:var(--red)}
.btn.ghost.danger:hover:not(:disabled){background:var(--red-soft)}
.btn:disabled{background:#eef2f7;border-color:var(--line);
 color:#94a3b8;cursor:default}
.btn.ghost:disabled{background:transparent;border-color:transparent;
 color:#94a3b8}
.btn.ghost.row-del{color:var(--muted)}
.btn.ghost.row-del:hover:not(:disabled){color:var(--red);
 background:var(--red-soft)}
.btn .spinner{display:none;width:14px;height:14px;border-radius:50%;
 border:2px solid rgba(37,99,235,.25);border-top-color:var(--blue);
 animation:spin .7s linear infinite}
.btn.primary .spinner{border-color:rgba(255,255,255,.35);
 border-top-color:#fff}
.btn.loading .spinner{display:block}
.btn.loading svg{display:none}
@keyframes spin{to{transform:rotate(360deg)}}
select.ctl,.text-input:is(select),.compose select,.tl-filters select,
.logbar select{appearance:none;-webkit-appearance:none;
 padding-right:28px;cursor:pointer;
 background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%2364748b' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E");
 background-repeat:no-repeat;background-position:right 9px center}
select.ctl:hover,.compose select:hover,.tl-filters select:hover,
.logbar select:hover{border-color:#a9c8f8}
input.ctl:focus,.text-input:focus,.mail-search:focus,
.logbar input:focus,select.ctl:focus,.compose select:focus,
.tl-filters select:focus,.logbar select:focus,
.compose textarea:focus,textarea.ssh-input:focus{
 border-color:var(--blue);box-shadow:var(--ring)}
.text-input{width:100%;min-width:0;font-weight:400}
textarea.text-input{height:auto;min-height:64px;padding:7px 12px;
 font-family:Consolas,monospace;font-size:13px;line-height:1.55;
 resize:vertical}
input[type=datetime-local].text-input{font-weight:400}
/* segmented filter: same outer box, solid fill marks the choice */
.seg{display:inline-flex;height:var(--ctl-h);padding:2px;gap:2px;
 border:1px solid var(--line);border-radius:var(--ctl-r);
 background:#e9eff7}
.seg button{border:0;background:transparent;font-size:13px;
 font-weight:550;padding:0 13px;border-radius:5px;cursor:pointer;
 color:var(--muted);white-space:nowrap;
 transition:background .12s,color .12s,box-shadow .12s}
.seg button:hover{color:var(--ink)}
.seg button.active{background:var(--surface);color:var(--blue-dark);
 font-weight:650;box-shadow:0 1px 3px rgba(15,42,80,.14),
  0 0 0 1px rgba(15,42,80,.03)}
/* status label: one chip shape everywhere */
.chip{display:inline-flex;align-items:center;height:21px;
 font-size:11.5px;font-weight:600;padding:0 8px;border-radius:999px;
 border:1px solid var(--line);background:#f1f5f9;color:#475569;
 white-space:nowrap;letter-spacing:.01em;
 font-variant-numeric:tabular-nums}
.chip.ok{background:var(--green-soft);border-color:var(--green-line);
 color:var(--green)}
.chip.blue{background:var(--ice);border-color:#bfdbfe;
 color:var(--blue-dark)}
.chip.bad{background:var(--red-soft);border-color:var(--red-line);
 color:var(--red)}
.chip.warn{background:var(--amber-soft);border-color:var(--amber-line);
 color:var(--amber)}
.row-check{width:15px;height:15px;accent-color:var(--blue);
 flex-shrink:0;cursor:pointer;margin:0}
/* switch: same 32px row rhythm, smaller than before */
.switch{position:relative;width:38px;height:22px;flex-shrink:0;
 cursor:pointer;display:inline-block}
.switch input{position:absolute;inset:0;opacity:0;margin:0;
 cursor:pointer}
.switch i{position:absolute;inset:0;background:#c3d0df;
 border-radius:999px;transition:.15s;pointer-events:none}
.switch i:before{content:"";position:absolute;width:16px;height:16px;
 left:3px;top:3px;background:var(--surface);border-radius:50%;
 transition:.15s;box-shadow:0 1px 2px rgba(15,23,42,.25)}
.switch input:checked+i{background:var(--blue)}
.switch input:checked+i:before{transform:translateX(16px)}
.switch input:focus-visible+i{box-shadow:var(--ring)}
.switch input:disabled{cursor:not-allowed}
.switch input:disabled+i{background:repeating-linear-gradient(45deg,
 #e6ecf3 0 6px,#eef2f7 6px 12px)}
.state{font-size:12px;color:var(--muted);white-space:nowrap}
.state.on{color:var(--blue-dark);font-weight:600}
.state.warn{color:var(--amber);font-weight:600}
/* ---------- frame ---------- */
aside{width:192px;background:linear-gradient(180deg,#fff,#f8fbff);
 border-right:1px solid var(--line);display:flex;
 flex-direction:column;padding:20px 12px 12px;flex-shrink:0}
.logo{font-size:16px;font-weight:700;padding:0 10px;
 letter-spacing:-.01em;display:flex;align-items:center;gap:8px}
.logo:before{content:"";width:9px;height:9px;border-radius:3px;
 background:var(--blue);flex-shrink:0;
 box-shadow:0 0 0 3px var(--ice)}
.logo-ver{font-size:12px;color:var(--faint);padding:2px 10px 18px 27px;
 font-variant-numeric:tabular-nums}
nav{display:flex;flex-direction:column;gap:2px}
nav button{position:relative;display:flex;align-items:center;gap:9px;
 height:34px;padding:0 10px;border:0;border-radius:8px;
 background:transparent;color:var(--body);font-size:13.5px;
 cursor:pointer;text-align:left;
 transition:background .12s,color .12s}
nav button svg{width:17px;height:17px;flex-shrink:0;color:var(--faint);
 transition:color .12s}
nav button:hover{background:#edf3fa;color:var(--ink)}
nav button:hover svg{color:var(--muted)}
nav button.active{background:var(--ice);color:var(--blue-dark);
 font-weight:650;box-shadow:inset 0 0 0 1px #dbeafe}
nav button.active svg{color:var(--blue)}
nav button.active:before{content:"";position:absolute;left:-12px;
 top:8px;bottom:8px;width:3px;border-radius:0 3px 3px 0;
 background:var(--blue)}
.badge{margin-left:auto;background:var(--red);color:#fff;
 font-size:11px;font-weight:700;min-width:18px;height:18px;
 border-radius:999px;display:none;align-items:center;
 justify-content:center;padding:0 5px;
 font-variant-numeric:tabular-nums;
 box-shadow:0 0 0 2px var(--surface)}
.badge.show{display:inline-flex}
.exit{margin-top:auto;display:flex;align-items:center;gap:9px;
 height:34px;padding:0 10px;border:0;border-radius:8px;
 border-top:1px solid var(--line-soft);
 background:transparent;color:var(--muted);font-size:13.5px;
 cursor:pointer;text-align:left}
.exit svg{width:17px;height:17px}
.exit:hover{background:var(--red-soft);color:var(--red)}
main{flex:1;padding:26px 34px 34px;overflow-y:auto}
.wrap{max-width:824px;margin:0 auto}
.page{display:none}.page.active{display:block}
h1{font-size:20px;font-weight:680;margin-bottom:16px;
 letter-spacing:-.015em}
.sect{margin-bottom:16px;background:var(--surface);
 border:1px solid var(--line);border-radius:14px;
 padding:16px 18px 14px;box-shadow:var(--shadow)}
.sect>h2,.sect-head h2{font-size:13.5px;font-weight:650;
 color:var(--ink)}
.sect>h2{margin-bottom:6px}
.sect-head{display:flex;align-items:center;gap:8px;margin-bottom:8px;
 justify-content:space-between;
 min-height:var(--ctl-h)}
.sect-head .spacer{flex:1}
.sub{color:var(--muted);font-size:12px;margin-top:2px;line-height:1.5}
.hint{color:var(--muted);font-size:12px;line-height:1.6}
.empty{color:var(--muted);font-size:13px;padding:18px 12px;
 text-align:center;border:1px dashed var(--line);border-radius:10px;
 background:#fbfdff;margin:4px 0}
.btns{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.toolbar .count{color:var(--muted);font-size:12px;white-space:nowrap;
 font-variant-numeric:tabular-nums}
.vdiv{width:1px;height:20px;background:var(--line);flex-shrink:0}
/* dense rows: aligned columns, hairline separators */
.row{display:flex;align-items:center;gap:12px;padding:8px 8px;
 margin:0 -8px;border-top:1px solid var(--line-soft);
 border-radius:8px;transition:background .12s}
.row:hover{background:var(--hover)}
.row:first-of-type{border-top:0}
.row-main{min-width:0;flex:1}
.label{font-weight:600;font-size:13.5px;display:flex;
 align-items:center;gap:8px}
.label svg{width:16px;height:16px;color:var(--blue)}
.row-side{display:flex;align-items:center;gap:8px;flex-shrink:0;
 flex-wrap:wrap;justify-content:flex-end}
time{color:var(--muted);font-size:12px;white-space:nowrap;
 font-variant-numeric:tabular-nums}
/* ---------- overview ---------- */
.status{display:flex;align-items:center;gap:10px;padding:2px 0 0}
.dot{width:10px;height:10px;border-radius:50%;background:#cbd5e1;
 flex-shrink:0;transition:background .25s,box-shadow .25s;
 box-shadow:inset 0 0 0 1px rgba(15,42,80,.08)}
.dot.on{background:#22c55e;box-shadow:0 0 0 4px var(--green-soft)}
.dot.busy{background:#d97706;box-shadow:0 0 0 4px var(--amber-soft);
 animation:pulse 1s ease-in-out infinite}
@keyframes pulse{50%{box-shadow:0 0 0 7px rgba(217,119,6,.12)}}
.status b{font-size:16px;font-weight:650}
.pid{margin-left:auto;color:var(--muted);font-size:12px;
 font-variant-numeric:tabular-nums}
.meta{display:flex;flex-wrap:wrap;gap:6px 28px;padding:10px 0 0;
 color:var(--muted);font-size:13px}
.meta .k{margin-right:7px}
.meta .v{color:var(--ink);font-weight:550;
 font-variant-numeric:tabular-nums}
.meta .v.mono{font-family:ui-monospace,"Cascadia Mono",Consolas,
 monospace;font-size:12px}
.upd-link{color:var(--blue-dark);cursor:pointer;font-weight:550;
 margin-left:8px;background:none;border:0;font-size:13px;padding:0}
.upd-link:hover{text-decoration:underline}
#page-home .btns{margin-top:14px}
.need{display:flex;gap:10px;align-items:flex-start;padding:9px 8px;
 margin:0 -8px;border-radius:8px;
 border-top:1px solid var(--line-soft);transition:background .12s}
.need:hover{background:var(--hover)}
.need:first-of-type{border-top:0}
.need>svg{width:17px;height:17px;flex-shrink:0;margin-top:2px;
 color:var(--amber)}
.need .grow{flex:1;min-width:0}
.need .t{font-weight:600;font-size:13.5px}
.need .d{color:var(--muted);font-size:12px;margin-top:2px;
 line-height:1.55;word-break:break-word}
.doing{display:grid;align-items:center;column-gap:10px;
 grid-template-columns:9px 104px 1fr auto 64px;
 padding:7px 8px;margin:0 -8px;border-radius:8px;
 border-top:1px solid var(--line-soft);transition:background .12s}
.doing:hover{background:var(--hover)}
.doing:first-of-type{border-top:0}
.adot{width:9px;height:9px;border-radius:50%;flex-shrink:0;
 box-shadow:0 0 0 3px var(--line-soft)}
.doing .who{font-weight:600;white-space:nowrap;overflow:hidden;
 text-overflow:ellipsis}
.doing .what{color:var(--muted);font-size:12.5px;overflow:hidden;
 text-overflow:ellipsis;white-space:nowrap;min-width:0}
.doing .state{text-align:right}
/* update banner */
#upd-banner{display:none;background:var(--ice);
 border:1px solid #bfdbfe;border-radius:14px;padding:14px 16px;
 margin-bottom:16px;box-shadow:var(--shadow)}
#upd-banner.show{display:block}
#upd-banner .t{font-weight:650;display:flex;align-items:center;
 gap:8px}
#upd-banner .t svg{width:16px;height:16px;color:var(--blue)}
#upd-notes{color:var(--muted);font-size:12px;line-height:1.6;
 margin-top:4px;display:-webkit-box;-webkit-line-clamp:2;
 -webkit-box-orient:vertical;overflow:hidden}
#upd-actions{display:flex;gap:8px;margin-top:10px;align-items:center}
#upd-progress{display:none;margin-top:10px;color:var(--muted);
 font-size:12px}
#upd-bar{height:4px;background:#dbeafe;border-radius:2px;
 margin-top:6px;overflow:hidden}
#upd-bar i{display:block;height:100%;width:0;background:var(--blue);
 border-radius:2px;transition:width .3s}
/* ---------- agents ---------- */
.agent{padding:10px 8px;margin:0 -8px;border-radius:10px;
 border-top:1px solid var(--line-soft);transition:background .12s}
.agent:hover{background:#f8fbff}
.agent:first-of-type{border-top:0}
.agent-line1{display:flex;align-items:center;gap:8px;min-height:24px}
.agent-line1 .name{font-weight:650}
.agent-line1 .meta-r{margin-left:auto;color:var(--muted);
 font-size:12px;white-space:nowrap}
.agent-line2{color:var(--muted);font-size:12px;margin-top:3px;
 line-height:1.55;word-break:break-word;display:flex;
 align-items:center;gap:8px;flex-wrap:wrap}
.agent-line2 .warn{color:var(--amber);font-weight:600}
details.fold{margin-top:6px}
details.fold>summary{cursor:pointer;color:var(--blue-dark);
 font-size:13px;font-weight:550;padding:4px 0;list-style:none;
 width:fit-content}
details.fold>summary::-webkit-details-marker{display:none}
details.fold>summary:before{content:"› ";font-weight:700}
details.fold[open]>summary:before{content:"⌄ "}
.ds{margin-top:4px}
.ds-group{margin-top:14px}
.ds-group:first-of-type{margin-top:8px}
.ds-title{font-size:12.5px;font-weight:650;margin-bottom:6px}
.ds-actions{display:flex;gap:8px;align-items:center;margin-top:14px;
 padding-top:12px;border-top:1px solid var(--line)}
.form-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px}
.field-label{display:block;color:var(--muted);font-size:12px;
 margin-bottom:5px}
.caps{display:grid;grid-template-columns:1fr 1fr;column-gap:28px}
.cap-row{display:flex;align-items:center;justify-content:space-between;
 gap:12px;padding:6px 6px;margin:0 -6px;border-radius:7px;
 border-top:1px solid var(--line-soft);transition:background .12s}
.cap-row:hover{background:var(--hover)}
 font-size:13px;color:var(--body);cursor:pointer}
.cap-row .cap-name{flex:1;min-width:0;white-space:nowrap}
.approve-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;
 margin-top:10px}
@media(max-width:760px){.approve-grid{grid-template-columns:1fr}}
.approve-opt{border:1px solid var(--line);border-radius:12px;
 padding:14px;background:#fbfdff;box-shadow:var(--shadow)}
.approve-opt h3{font-size:13.5px;margin-bottom:3px}
.approve-opt .stack{margin-top:10px}
.approve-opt .caps{margin-top:8px}
.ssh-key{border-top:1px solid var(--line);padding:7px 0}
.ssh-key .fp{font-family:Consolas,monospace;font-size:12px;
 color:var(--muted);word-break:break-all;margin-top:2px}
textarea.ssh-input{width:100%;border:1px solid var(--ctl-line);
 border-radius:var(--ctl-r);padding:7px 12px;
 font-family:Consolas,monospace;font-size:12px;color:var(--ink);
 background:var(--surface);outline:none;resize:vertical;
 line-height:1.55}
.danger-zone{margin-top:12px;border-top:1px solid #fecaca;
 padding-top:10px}
.danger-zone .dz-t{color:var(--red);font-weight:650;font-size:12px;
 display:flex;align-items:center;gap:7px;margin-bottom:6px}
.danger-zone .dz-t svg{width:15px;height:15px}
/* ---------- timeline: ledger rows ---------- */
#page-timeline h1{margin-bottom:12px}
.tl-tools{position:sticky;top:-26px;z-index:5;
 background:rgba(244,247,251,.92);backdrop-filter:blur(8px);
 padding:12px 2px 10px;border-bottom:1px solid var(--line);
 display:flex;flex-direction:column;gap:8px}
#task-list:not(:empty),#confirm-list:not(:empty){
 background:var(--surface);border:1px solid var(--line);
 border-radius:14px;padding:14px 18px;box-shadow:var(--shadow);
 margin-top:12px}
#timeline-list{background:var(--surface);border:1px solid var(--line);
 border-radius:14px;padding:8px 14px;box-shadow:var(--shadow);
 margin-top:12px}
.tl-tools select{max-width:190px}
#timeline-attention .attn{margin:8px 6px 2px;color:var(--amber);
 font-weight:600;font-size:12.5px}
.tl{padding:7px 8px;margin:0 -8px;
 border-top:1px solid var(--line-soft);border-radius:8px;
 transition:background .12s}
.tl:first-of-type{border-top:0}
.tl:hover,.mail:hover,.ev:hover{background:var(--hover)}
.tl-main{display:grid;align-items:center;column-gap:10px;
 grid-template-columns:16px 82px 96px 1fr auto auto auto;
 min-height:24px}
.tl .who{font-weight:600;white-space:nowrap;overflow:hidden;
 text-overflow:ellipsis;font-size:13px}
.tl .what{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;
 white-space:nowrap;color:var(--body);font-size:13px}
.tl .tl-meta{color:var(--muted);font-size:12px;white-space:nowrap;
 font-variant-numeric:tabular-nums}
.tl details{margin:2px 0 2px 26px}
.tl summary{cursor:pointer;color:var(--muted);font-size:12px;
 list-style:none;width:fit-content;padding:2px 0}
.tl summary::-webkit-details-marker{display:none}
.tl summary:before{content:"› ";font-weight:700}
.tl details[open]>summary:before{content:"⌄ "}
.tl .detail{color:var(--muted);font-size:12px;line-height:1.65;
 padding:3px 0 2px;word-break:break-word}
.tl .recon{margin:4px 0 2px 26px}
.tl .recon .detail{padding:0}
.tl .recon .btns{margin-top:6px}
.tl .folded-inner{margin-left:26px}
.task-row .row-main{display:flex;align-items:baseline;gap:10px;
 min-width:0}
.task-row .sub{margin-top:0;white-space:nowrap}
/* ---------- events / listeners ---------- */
.ev{display:grid;align-items:center;column-gap:12px;
 grid-template-columns:82px auto 1fr auto;padding:6px 8px;
 margin:0 -8px;border-top:1px solid var(--line-soft);
 font-size:13px;border-radius:8px;transition:background .12s}
.ev:first-child{border-top:0}
.ev .etype{font-weight:600;white-space:nowrap}
.ev .efolder{color:var(--muted);overflow:hidden;
 text-overflow:ellipsis;white-space:nowrap;font-size:12.5px}
/* ---------- mailbox ---------- */
#page-mailbox.active{display:flex;flex-direction:column;
 height:calc(100vh - 60px)}
#page-mailbox h1{margin-bottom:12px}
.mail-tools{display:flex;align-items:center;gap:8px;flex-wrap:wrap;
 padding:12px 14px;background:var(--surface);
 border:1px solid var(--line);border-radius:14px 14px 0 0;
 border-bottom:1px solid var(--line-soft)}
.mail-search{width:170px;font-weight:400}
.mail-count{color:var(--muted);font-size:12px;white-space:nowrap}
#mail-list{flex:1;min-height:0;overflow-y:auto;
 background:var(--surface);border:1px solid var(--line);
 border-top:0;border-radius:0 0 14px 14px;padding:4px 14px;
 box-shadow:var(--shadow)}
.mail{display:flex;gap:10px;padding:9px 8px;margin:0 -8px;
 border-top:1px solid var(--line-soft);align-items:flex-start;
 cursor:pointer;border-radius:8px;transition:background .12s}
.mail:first-of-type{border-top:0}
.mail .row-check{margin-top:3px}
.mail .grow{flex:1;min-width:0}
.mail .head{font-weight:600;font-size:13.5px;display:flex;gap:8px;
 align-items:center;flex-wrap:wrap;min-height:24px}
.mail .head .acts{margin-left:auto;display:flex;gap:2px}
.mail .body{color:var(--muted);font-size:13px;line-height:1.55;
 margin-top:1px;word-break:break-word;white-space:pre-wrap;
 display:-webkit-box;-webkit-line-clamp:2;
 -webkit-box-orient:vertical;overflow:hidden}
.mail .foot{color:var(--amber);font-size:12px;margin-top:2px}
.unread-dot{width:8px;height:8px;border-radius:50%;
 background:var(--blue);flex-shrink:0;margin-top:7px;
 box-shadow:0 0 0 3px var(--ice)}
.compose{display:flex;gap:8px;align-items:flex-end;margin-top:12px;
 padding:12px 14px;background:var(--surface);
 border:1px solid var(--line);border-radius:14px;
 box-shadow:var(--shadow)}
.compose select{max-width:170px}
.compose textarea{flex:1;min-width:0;min-height:var(--ctl-h);
 border:1px solid var(--ctl-line);border-radius:var(--ctl-r);
 padding:6px 12px;color:var(--ink);background:var(--surface);
 outline:none;resize:none;line-height:1.5;max-height:120px;
 overflow-y:auto;font-size:13.5px}
.send-hint{color:var(--muted);font-size:12px;padding:5px 2px 0;
 text-align:right}
.mail-detail-body{white-space:pre-wrap;word-break:break-word;
 line-height:1.7;color:var(--body);max-height:46vh;overflow-y:auto;
 text-align:left}
/* ---------- settings ---------- */
.switch-grid{display:grid;grid-template-columns:1fr 1fr;column-gap:36px}
@media(max-width:760px){.switch-grid{grid-template-columns:1fr}}
.field{padding:10px 8px;margin:0 -8px;border-radius:8px;
 border-top:1px solid var(--line-soft);transition:background .12s}
.field:hover{background:#f8fbff}
.field:first-of-type{border-top:0}
.field>label{display:block;font-weight:600;font-size:13.5px;
 margin-bottom:6px}
.field .sub{margin:-2px 0 8px}
.inline-form{display:flex;gap:8px}
.inline-form .text-input{flex:1}
.save-bar{padding:12px 2px 0;display:flex;justify-content:flex-end;
 border-top:1px solid var(--line-soft);margin-top:4px}
/* ---------- logs ---------- */
#page-logs.active{display:flex;flex-direction:column;
 height:calc(100vh - 60px)}
#page-logs h1{margin-bottom:12px}
.logbar{display:flex;gap:8px;align-items:center;margin-bottom:12px;
 flex-wrap:wrap;padding:12px 14px;background:var(--surface);
 border:1px solid var(--line);border-radius:14px;
 box-shadow:var(--shadow)}
.logbar input{flex:1;min-width:150px;font-weight:400}
.logcount{color:var(--muted);font-size:12px;white-space:nowrap;
 font-variant-numeric:tabular-nums}
div.log{flex:1;min-height:0;background:#fbfdff;
 border:1px solid var(--line);border-radius:14px;padding:8px 10px;
 box-shadow:var(--shadow);
 font-family:Consolas,monospace;font-size:12px;line-height:1.6;
 overflow:auto;color:var(--body)}
div.log .ln{white-space:pre-wrap;word-break:break-all;
 padding:1px 6px;border-radius:4px}
div.log .ln:hover{background:var(--hover)}
div.log .lv-ERROR,div.log .lv-CRITICAL{color:var(--red)}
div.log .lv-WARNING{color:var(--amber)}
div.log .lv-DEBUG{color:#94a3b8}
div.log .empty{color:var(--muted);padding:8px 6px}
/* ---------- about / dialogs ---------- */
.about-ver{color:var(--muted);font-weight:500}
.about-p{color:var(--body);line-height:1.7;font-size:13px;
 margin:8px 0}
.about-p b{color:var(--ink)}
.link-row{display:flex;gap:8px;padding:10px 6px 0;flex-wrap:wrap}
.layer{display:flex;gap:16px;padding:8px 8px;margin:0 -8px;
 border-radius:8px;border-top:1px solid var(--line-soft);
 font-size:13px;line-height:1.6}
.layer:first-of-type{border-top:0}
.layer b{flex-shrink:0;width:52px}
.layer span{color:var(--muted)}
#toast{position:fixed;bottom:24px;left:50%;
 transform:translateX(-50%) translateY(6px);background:var(--ink);
 color:#fff;padding:10px 18px;border-radius:10px;opacity:0;
 box-shadow:0 12px 32px -12px rgba(15,23,42,.45);
 pointer-events:none;transition:.22s;font-size:13px;z-index:50;
 max-width:80vw;text-align:center}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
#toast.error{background:#b91c1c}
#modal,.modal-wrap{position:fixed;inset:0;
 background:rgba(15,23,42,.42);backdrop-filter:blur(3px);
 display:none;align-items:center;
 justify-content:center;z-index:60}
#modal.show{display:flex}
.dialog{background:var(--surface);border-radius:16px;padding:22px;
 width:380px;max-width:92vw;border:1px solid var(--line);
 box-shadow:0 24px 56px -20px rgba(15,23,42,.35)}
.dialog.wide{max-width:560px;width:92%}
.dialog h2{font-size:16px;margin-bottom:8px}
.dialog p{color:var(--body);line-height:1.6;margin-bottom:18px}
.dialog .btns{justify-content:flex-end}
.dialog .btns.spread{justify-content:flex-start;margin-top:14px}
@media(prefers-reduced-motion:reduce){
 *,*:before,*:after{animation:none!important;
  transition:none!important}}
.sect>.agent-line2{padding:0}
.stack{margin-top:10px}
.tl-main details{display:contents}
.tl-main .detail{grid-column:2/-1}
.tl details.folded{margin:2px 0 2px 26px}
</style></head><body>
<aside>
 <div class="logo">FastMesh</div>
 <div class="logo-ver" id="logo-ver">v—</div>
 <nav>
  <button data-page="home" class="active">__ICON_dashboard__概览</button>
  <button data-page="agents">__ICON_users__接入 Agent<span class="badge" id="badge-agents"></span></button>
  <button data-page="timeline">__ICON_history__时间线<span class="badge" id="badge-timeline"></span></button>
  <button data-page="mailbox">__ICON_mail__信箱<span class="badge" id="badge-mailbox"></span></button>
  <button data-page="listeners">__ICON_radio__监听</button>
  <button data-page="settings">__ICON_settings__设置</button>
  <button data-page="logs">__ICON_filetext__日志</button>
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
    <button class="btn primary" id="upd-download"
     onclick="downloadUpdate()">下载并安装</button>
    <button class="btn ghost" onclick="skipUpdate()">跳过此版本</button>
    <button class="btn ghost" onclick="dismissUpdate()">关闭</button>
   </div>
   <div id="upd-progress"><span id="upd-progress-text">正在下载…</span>
    <div id="upd-bar"><i></i></div></div>
  </div>
  <div class="sect">
   <div class="status"><span class="dot" id="dot"></span><b id="status">检测中…</b>
    <span class="pid" id="m-pid" hidden></span></div>
   <div class="meta">
    <span><span class="k">地址</span><span class="v mono" id="m-listen">—</span></span>
    <span><span class="k">运行时长</span><span class="v" id="m-uptime">—</span></span>
    <span><span class="k">版本</span><span class="v" id="m-version">—</span><button class="upd-link" id="upd-state"
     onclick="checkUpdate(true)"></button></span>
   </div>
   <div class="btns">
    <button class="btn primary" id="btn-start" onclick="act('start_service')">__ICON_play__<span>启动</span><span class="spinner"></span></button>
    <button class="btn danger" id="btn-stop" onclick="act('stop_service')">__ICON_stop__<span>停止</span><span class="spinner"></span></button>
    <button class="btn" id="btn-restart" onclick="act('restart_service')">__ICON_restart__<span>重启</span><span class="spinner"></span></button>
   </div>
  </div>
  <div class="sect">
   <div class="sect-head"><h2>需要你处理</h2></div>
   <div id="home-needs"><div class="empty">加载中…</div></div>
  </div>
  <div class="sect">
   <div class="sect-head"><h2>谁在做什么</h2>
    <button class="btn ghost" onclick="goPage('timeline')">看时间线</button></div>
   <div id="home-doing"><div class="empty">加载中…</div></div>
  </div>
  <div class="sect">
   <div class="sect-head"><h2>最近事件</h2>
    <button class="btn ghost" onclick="goPage('listeners')">查看全部</button></div>
   <div id="home-events"><div class="empty">加载中…</div></div>
  </div>
 </section>
 <section class="page" id="page-agents">
  <h1>接入 Agent</h1>
  <div class="sect" id="device-sect" hidden>
   <div class="sect-head"><h2>设备绑定申请</h2>
    <button class="btn ghost" onclick="loadAgents()">刷新</button></div>
   <div id="device-list"></div>
  </div>
  <div class="sect">
   <div class="sect-head"><h2>接入新 Agent</h2>
    <button class="btn ghost" onclick="exportKit()">__ICON_folder__导出接入包</button></div>
   <div class="agent-line2">新 Agent 先进同一个内网、主动申请绑定，你在这里批准。</div>
  </div>
  <div class="sect">
   <div class="sect-head"><h2>已登记 Agent</h2>
    <button class="btn ghost" onclick="loadAgents()">刷新</button></div>
   <div id="agent-list"><div class="empty">加载中…</div></div>
  </div>
 </section>
 <section class="page" id="page-timeline">
  <h1>时间线</h1>
  <div class="tl-tools">
   <div class="toolbar">
    <div class="seg" id="tl-filter">
     <button data-f="all" class="active" onclick="setTlFilter('all')">全部</button>
     <button data-f="failed" onclick="setTlFilter('failed')">失败</button>
     <button data-f="recon" onclick="setTlFilter('recon')">待核对</button>
     <button data-f="approve" onclick="setTlFilter('approve')">待批准</button>
    </div>
    <select class="ctl" id="tl-agent" aria-label="按 Agent 筛选"
     onchange="setTlAgent(this.value)">
     <option value="all">全部 Agent</option></select>
    <select class="ctl" id="tl-kind" aria-label="按操作类型筛选"
     onchange="setTlKind(this.value)">
     <option value="all">全部类型</option></select>
    <span class="spacer"></span>
    <button class="btn ghost" onclick="loadTimeline()">__ICON_refresh__刷新</button>
   </div>
   <div class="toolbar">
    <span class="count" id="tl-count"></span>
    <span class="spacer"></span>
    <button class="btn ghost" onclick="tlSelectAll()">全选</button>
    <button class="btn ghost danger" id="tl-del-sel" disabled
     onclick="deleteTlSelected()">删除选中</button>
    <span class="vdiv"></span>
    <select class="ctl" id="tl-clean-age" aria-label="删除多久以前的记录">
     <option value="3600">1 小时前</option>
     <option value="86400" selected>24 小时前</option>
     <option value="604800">7 天前</option>
     <option value="2592000">30 天前</option>
    </select>
    <button class="btn ghost" onclick="cleanupTimeline()">删除旧记录</button>
    <button class="btn ghost danger" onclick="clearTimeline()">清空全部</button>
   </div>
  </div>
  <div id="timeline-attention"></div>
  <div id="task-list"></div>
  <div id="confirm-list"></div>
  <div id="timeline-list"><div class="empty">加载中…</div></div>
 </section>
 <section class="page" id="page-mailbox">
  <h1>信箱</h1>
  <div class="mail-tools">
   <div class="seg" id="mail-filter">
    <button data-f="all" class="active" onclick="setMailFilter('all')">全部</button>
    <button data-f="unread" onclick="setMailFilter('unread')">未读</button>
   </div>
   <input class="mail-search" id="mail-q" placeholder="搜索留言"
    oninput="renderMailbox(mailCache)">
   <span class="mail-count" id="mail-count"></span>
   <span class="spacer"></span>
   <button class="btn ghost danger" id="mail-del-sel" disabled
    onclick="deleteMailSelected()">删除选中</button>
   <button class="btn ghost" onclick="exportMailboxMd()">导出</button>
   <button class="btn ghost" onclick="loadMailbox()">刷新</button>
  </div>
  <div id="mail-list"><div class="empty">加载中…</div></div>
  <div>
   <div class="compose">
    <select id="mail-to" aria-label="发给"></select>
    <textarea id="mail-body" rows="1" placeholder="写点什么…"
     oninput="growCompose(this)"
     onkeydown="if(event.key==='Enter'&&event.shiftKey&&!event.isComposing){event.preventDefault();ownerSendMail();}"></textarea>
    <button class="btn primary" onclick="ownerSendMail()">发送</button>
   </div>
   <div class="send-hint">Enter 换行 · Shift+Enter 发送</div>
  </div>
 </section>
 <section class="page" id="page-listeners">
  <h1>监听</h1>
  <div class="sect">
   <div class="sect-head"><h2>最近事件</h2>
    <span class="row-side"><span class="state">自动更新</span>
    <button class="btn ghost" onclick="clearEvents()">清空</button></span></div>
   <div id="event-list"><div class="empty">还没有事件</div></div>
  </div>
  <div class="sect"><div class="sect-head"><h2>软件</h2></div>
   <div id="adapter-list"><div class="empty">加载中…</div></div></div>
 </section>
 <section class="page" id="page-settings">
  <h1>设置</h1>
  <div class="sect"><h2>通用</h2>
   <div class="switch-grid">
   <div class="row"><div class="row-main"><div class="label">开机自启</div></div>
    <label class="switch"><input type="checkbox" id="autostart"
     onchange="setAutostart(this)"><i></i></label></div>
   <div class="row"><div class="row-main"><div class="label">自动检查更新</div></div>
    <label class="switch"><input type="checkbox" id="auto-update"
     onchange="setAutoUpdate(this)"><i></i></label></div>
   </div>
  </div>
  <div class="sect"><h2>气泡与接管</h2>
   <div class="switch-grid">
   <div class="row"><div class="row-main"><div class="label">控制光晕</div></div>
    <label class="switch"><input type="checkbox" id="ov-glow"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div class="row-main"><div class="label">顶部气泡</div></div>
    <label class="switch"><input type="checkbox" id="ov-badge"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div class="row-main"><div class="label">你接管时暂停</div></div>
    <label class="switch"><input type="checkbox" id="ov-takeover"
     onchange="setOverlay()"><i></i></label></div>
   <div class="row"><div class="row-main"><div class="label">允许申请恢复</div></div>
    <label class="switch"><input type="checkbox" id="ov-resume-req"
     onchange="setOverlay()"><i></i></label></div>
   </div>
   <div class="sub" title="气泡颜色图例">气泡圆点看任务：<span style="color:#22c55e">●</span>运行中 <span style="color:#3b82f6">●</span>等待 <span style="color:#ef4444">●</span>受阻/待核对 <span style="color:#94a3b8">●</span>过期；边框看应用：<span style="color:#2563eb">■</span>正常 <span style="color:#16a34a">■</span>已恢复 <span style="color:#dc2626">■</span>已暂停/锁定。上边断口是时长，下边断口是当前操作。</div>
  </div>
  <div class="sect"><h2>共享文件夹</h2>
   <div class="field"><label for="exchange-dir">交换文件放这里</label>
    <div class="sub">日志、留言和 Agent 之间传的文件都放这个文件夹，Agent 能看到这个路径</div>
    <div class="inline-form">
     <input id="exchange-dir" class="text-input" spellcheck="false">
     <button class="btn" onclick="pickExchange()">选择文件夹</button>
     <button class="btn primary" onclick="saveExchange()">保存</button>
    </div></div>
  </div>
  <div class="sect"><h2>网络与安全</h2>
   <div class="field"><label for="host">监听地址</label>
    <div class="sub">不要填 0.0.0.0</div>
    <input id="host" class="text-input" spellcheck="false"
     placeholder="127.0.0.1 或内网地址"></div>
   <div class="field"><label for="ips">允许访问的 IP</label>
    <div class="sub">一行一个，本机建议保留</div>
    <textarea id="ips" class="text-input" spellcheck="false"></textarea></div>
   <div class="save-bar">
    <button class="btn primary" onclick="saveNetwork()">保存网络设置</button></div>
  </div>
 </section>
 <section class="page" id="page-logs">
  <h1>日志</h1>
  <div class="logbar">
   <input id="log-q" placeholder="搜索" oninput="renderLog()">
   <select id="log-level" onchange="renderLog()">
    <option value="">全部级别</option>
    <option value="INFO">信息</option>
    <option value="WARNING">警告</option>
    <option value="ERROR">错误</option>
   </select>
   <span class="logcount" id="log-count"></span>
   <span class="spacer"></span>
   <button class="btn ghost" onclick="loadLog()">__ICON_refresh__刷新</button>
   <button class="btn ghost" onclick="api().open_log_dir()">__ICON_folder__打开目录</button>
   <button class="btn ghost danger" onclick="clearLogs()">清空日志</button>
  </div>
  <div class="log" id="log"><div class="empty">加载中…</div></div>
 </section>
 <section class="page" id="page-about">
  <h1>关于</h1>
  <div class="sect">
   <div class="row"><div class="row-main"><div class="label">FastMesh <span id="about-ver" class="about-ver">版本 —</span></div>
    <div class="sub">让 Agent 通过内网使用这台 Windows 电脑</div></div>
    <div class="row-side"><span class="state" id="about-upd-state"></span>
     <button class="btn" id="about-check"
      onclick="checkUpdate(true)">__ICON_refresh__检查更新</button></div></div>
   <div class="row"><div class="row-main"><div class="label">作者</div>
    <div class="sub">wulaxy、Muse Spark</div></div></div>
   <div class="row"><div class="row-main"><div class="label">许可证</div>
    <div class="sub">MIT</div></div></div>
   <div class="link-row">
    <button class="btn ghost" onclick="api().open_url('repo')">GitHub 仓库__ICON_external__</button>
    <button class="btn ghost" onclick="api().open_url('docs')">API 文档__ICON_external__</button>
   </div>
  </div>
 </section>
</div></main>
<div id="mail-detail" class="modal-wrap" style="display:none" onclick="if(event.target===this)closeMailDetail()">
 <div class="dialog wide">
  <h2 id="md-title"></h2>
  <p class="hint" id="md-meta"></p>
  <div class="mail-detail-body" id="md-body"></div>
  <div class="btns spread">
   <button class="btn ghost danger" id="md-delete">删除</button>
   <span class="spacer"></span>
   <button class="btn" id="md-reply">回复</button>
   <button class="btn primary" onclick="closeMailDetail()">关闭</button>
  </div></div></div>
<div id="toast"></div>
<div id="modal"><div class="dialog"><h2 id="m-title"></h2><p id="m-text"></p>
 <div class="btns"><button class="btn" id="m-cancel" onclick="closeModal()">取消</button>
 <button class="btn primary" id="m-ok">确定</button></div></div></div>
<script>
const api = () => window.pywebview.api;
let busy=false, modalCb=null, upBase=null, upAt=0, isRunning=false, logLines=[];
let autoUpdate=true, upd=null, updDismissed=false, updDownloading=false;
let tlFilter='all', tlAgent='all', tlKind='all', tlData=null, overview=null;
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
 if(name==='home'){loadHomeEvents();loadOverview();}
}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>goPage(b.dataset.page));
function esc(t){const d=document.createElement('div');
 d.textContent=t==null?'':String(t);return d.innerHTML;}
function fmtTime(ts){
 if(!ts)return'';
 const d=typeof ts==='number'?new Date(ts*1000):new Date(ts);
 if(isNaN(d))return'';
 return d.toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',
  hour:'2-digit',minute:'2-digit',hour12:false});}
function agoText(sec){
 if(sec==null)return'尚未连接';
 if(sec<60)return Math.floor(sec)+' 秒前';
 if(sec<3600)return Math.floor(sec/60)+' 分钟前';
 if(sec<86400)return Math.floor(sec/3600)+' 小时前';
 return Math.floor(sec/86400)+' 天前';}
/* ---------- events (humanized server-side) ---------- */
function evRow(e,deletable){
 const ids=(e.ids||[e.id]).filter(x=>x!=null);
 return '<div class="ev"><time>'+esc(fmtTime(e.ts))+'</time>'+
  '<span class="etype">'+esc(e.label||'有新事件')+
  (e.count>1?' ×'+e.count:'')+'</span>'+
  '<span class="efolder">'+esc(e.folder||'')+'</span>'+
  (deletable&&ids.length
   ?'<button class="btn ghost row-del ev-del" onclick="deleteEvents(['+
     ids.join(',')+'])">删除</button>':'')+'</div>';
}
function deleteEvents(ids){
 ask('删除事件','删掉这 '+ids.length+' 条事件记录？删了找不回来。',
  async()=>{
   const r=await api().delete_events(ids,false);
   if(r.ok){renderListeners(r);loadHomeEvents();
    toast('已删 '+r.deleted+' 条');}
   else toast('删除失败'+(r.error?'：'+r.error:''),true);});}
function clearEvents(){
 ask('清空最近事件','删掉全部事件记录？删了找不回来，监听本身不受影响。',
  async()=>{
   const r=await api().delete_events([],true);
   if(r.ok){renderListeners(r);loadHomeEvents();
    toast('已删 '+r.deleted+' 条');}
   else toast('删除失败'+(r.error?'：'+r.error:''),true);});}
async function loadHomeEvents(){
 try{
  const r=await api().get_recent_events(5);
  document.getElementById('home-events').innerHTML=r.events.length
   ?r.events.map(e=>evRow(e,false)).join('')
   :'<div class="empty">还没有事件</div>';
 }catch(e){}}
function renderListeners(r){
 const list=document.getElementById('adapter-list');
 list.innerHTML=r.adapters.map(a=>{
  const usable=a.detected&&a.supported!==false&&!(a.conflict&&!a.enabled);
  let state,cls='';
  if(a.supported===false)state='暂不支持';
  else if(a.conflict&&!a.enabled){state='冲突';cls=' warn';}
  else if(!a.detected)state='未检测到';
  else if(a.enabled){state='已开启';cls=' on';}
  else state='已关闭';
  const note=(a.conflict&&!a.enabled)?(a.note||'')
   :(!a.detected&&a.supported!==false?'装好后重启面板即可开启':'');
  return '<div class="row"><div class="row-main"><div class="label">'+
   esc(a.name)+'</div>'+
   (note?'<div class="sub">'+esc(note)+'</div>':'')+'</div>'+
   '<div class="row-side"><span class="state'+cls+'">'+state+'</span>'+
   '<label class="switch"><input type="checkbox" data-adapter="'+
   esc(a.id)+'" '+(a.enabled?'checked':'')+(usable?'':' disabled')+
   ' onchange="setListener(this)"><i></i></label></div></div>';
 }).join('')||'<div class="empty">暂无适配器</div>';
 const ev=document.getElementById('event-list');
 ev.innerHTML=r.events.length?r.events.map(e=>evRow(e,true)).join('')
   :'<div class="empty">还没有事件</div>';
}
async function loadListeners(){
 try{renderListeners(await api().get_listeners());}catch(e){}}
async function setListener(el){
 const r=await api().set_listener(el.dataset.adapter,el.checked);
 if(r&&r.ok){renderListeners(r);
  toast(el.checked?'监听已开启':'监听已关闭');}
 else{el.checked=!el.checked;
  toast('操作失败'+(r&&r.error?'：'+r.error:''),true);}}
/* ---------- overview ---------- */
function setBadge(id,n){
 const e=document.getElementById(id);
 e.textContent=n>99?'99+':String(n);
 e.classList.toggle('show',n>0);}
function doingText(a){
 const act=a.activity;
 const sub=(act&&act.is_subagent)?'子代理操作中 · ':'';
 if(a.current_task)return sub+a.current_task.title;
 if(act&&act.state==='running')return sub+'正在'+(act.intent||act.title||'操作');
 if(act&&act.state==='needs_reconciliation')return'有操作等你核对';
 if(act&&act.state==='failed')return'最近操作失败：'+(act.title||'');
 if(act&&(act.state==='recent'))return sub+(act.intent||act.title||'操作');
 return '空闲';}
function renderOverview(r){
 overview=r;
 setBadge('badge-mailbox',r.badges.mailbox);
 setBadge('badge-timeline',r.badges.timeline);
 setBadge('badge-agents',(r.badges&&r.badges.agents)||0);
 const needs=[];
 (r.confirmations||[]).forEach(c=>{
  needs.push('<div class="need">__ICON_alert__<div class="grow">'+
   '<div class="t">待批准：'+esc(c.agent_display_name||'Agent')+' 的高风险操作</div>'+
   '<div class="d">'+esc(c.summary)+' · '+Math.ceil(c.expires_in_seconds)+' 秒内有效</div></div>'+
   '<div class="row-side"><button class="btn primary" onclick="decideConfirm(\''+c.id+'\',true)">批准</button>'+
   '<button class="btn ghost" onclick="decideConfirm(\''+c.id+'\',false)">拒绝</button></div></div>');});
 (r.reconcile||[]).forEach(o=>{
  const what=o.intent||o.title||'操作';
  const lines=[];
  if(o.target)lines.push('目标：'+esc(o.target));
  else lines.push('目标：旧记录没存下具体内容');
  if(o.task_title)lines.push('任务：'+esc(o.task_title));
  lines.push('为什么要核对：'+esc(o.reason||'没法确认这步到底生效没有'));
  lines.push(esc(o.check_what||'请看这步该产生的效果现在有没有')+'。看完：效果对了点「确认生效」，不对或不用管了点「作废」。');
  lines.push('「确认生效」= 你看过现状、这步算做成了；'+
   '「作废」= 这条记录关掉、不再追究。两个都不撤销、也不重做。');
  needs.push('<div class="need">__ICON_alert__<div class="grow">'+
   '<div class="t">需要你核对：'+esc(o.agent||'Agent')+' · '+esc(what)+
   ' <span class="state">'+esc(fmtTime(o.started_at))+'</span></div>'+
   '<div class="d">'+lines.join('<br>')+'</div></div>'+
   '<div class="row-side"><button class="btn" onclick="reconcileExec(\''+(o.task_id||'')+'\',\''+o.id+'\',\'confirm\')">确认生效</button>'+
   '<button class="btn ghost" onclick="reconcileExec(\''+(o.task_id||'')+'\',\''+o.id+'\',\'void\')">作废</button></div></div>');});
 (r.device_pending||[]).forEach(d=>{
  needs.push('<div class="need">__ICON_alert__<div class="grow">'+
   '<div class="t">设备绑定申请：'+esc(d.device_name||'未命名设备')+'</div>'+
   '<div class="d">'+esc(d.ip)+(d.claimed_agent_id?' · 自称 '+esc(d.claimed_agent_id):'')+'</div></div>'+
   '<button class="btn primary" onclick="goPage(\'agents\')">去批准</button></div>');});
 if(r.unread_count)
  needs.push('<div class="need">__ICON_mail__<div class="grow">'+
   '<div class="t">信箱有 '+r.unread_count+' 条未读留言</div>'+
   '<div class="d">'+esc((r.unread[0]||{}).from_display_name||'')+'：'+
   esc(((r.unread[0]||{}).body||'').slice(0,60))+'</div></div>'+
   '<button class="btn ghost" onclick="goPage(\'mailbox\')">去看</button></div>');
 document.getElementById('home-needs').innerHTML=needs.length?needs.join('')
  :'<div class="empty">没有需要你处理的事。</div>';
 const doing=(r.doing||[]).filter(a=>a.enabled!==false);
 document.getElementById('home-doing').innerHTML=doing.length?doing.map(a=>
  '<div class="doing"><span class="adot" style="background:'+
  esc(a.color||'#64748b')+'"></span><span class="who">'+esc(a.display_name)+
  '</span><span class="what">'+esc(doingText(a))+'</span>'+
  (a.holds_gui_lease?'<span class="chip blue">正在用桌面</span>':'')+
  '<span class="state">'+esc(agoText(a.last_seen_age_seconds))+'</span></div>'
 ).join(''):'<div class="empty">还没有 Agent</div>';
}
async function loadOverview(){
 try{renderOverview(await api().get_overview());}catch(e){}}
/* ---------- timeline ---------- */
const TL_RESULT={success:['成功','ok'],failed:['失败','bad'],
 rejected:['已拒绝','bad'],unknown:['待确认','warn'],
 success_insufficient_verification:['已完成','']};
function tlResult(e){
 if(e.reconciliation&&e.reconciliation.state==='needed')
  return['待核对','warn'];
 if(e.status==='running')return['进行中','blue'];
 return TL_RESULT[e.verification_category]||
  (e.status==='failed'?['失败','bad']:['完成','ok']);}
function tlIsFailed(e){
 return e.status==='failed'||e.status==='rejected'||
  e.verification_category==='failed';}
function tlIsRecon(e){
 return !!(e.reconciliation&&e.reconciliation.state==='needed');}
function tlRow(e){
 const [rt,rc]=tlResult(e);
 const what=e.intent||e.title||'操作';
 const recon=e.reconciliation&&e.reconciliation.state==='needed';
 const meta=[TL_KINDS[tlKindOf(e)]||'',
  e.duration_ms!=null?(e.duration_ms>=1000
   ?(e.duration_ms/1000).toFixed(1)+' 秒':e.duration_ms+' 毫秒'):'',
  e.retries?'重试 '+e.retries+' 次':''].filter(Boolean).join(' · ');
 const detail=[];
 if(e.target)detail.push('目标：'+esc(e.target));
 if(e.summary)detail.push(esc(e.summary));
 if(e.task_title)detail.push('任务：'+esc(e.task_title));
 if(e.evidence&&e.evidence.effect_status)
  detail.push('效果：'+esc({confirmed:'已确认',not_confirmed:'未确认',
   violated:'不符',unknown:'未知',not_requested:'未验证',
   insufficient:'未确认'}[e.evidence.effect_status]||
   e.evidence.effect_status));
 const reconBlock=recon?'<div class="recon"><div class="detail">'
  +'需要你核对：这步没法确认生效没有。'
  +(e.target?'请看它现在是不是该有的样子：'+esc(e.target)+'。'
   :'请看这步该产生的效果现在有没有。')
  +'看完：效果对了点「确认生效」，不对或不用管了点「作废」。</div>'
  +'<div class="btns"><button class="btn" onclick="reconcileExec(\''
  +(e.task_id||'')+'\',\''+e.id+'\',\'confirm\')">确认生效</button>'
  +'<button class="btn ghost" onclick="reconcileExec(\''
  +(e.task_id||'')+'\',\''+e.id+'\',\'void\')">作废</button>'
  +'</div></div>':'';
 return '<div class="tl"><div class="tl-main">'
  +'<input type="checkbox" class="row-check tl-check" value="'
  +esc(e.id)+'" onchange="tlSelChanged()" aria-label="选中这条">'
  +'<time>'+esc(fmtTime(e.started_at))+'</time><span class="who">'
  +esc(e.owner_display_name||'')+'</span>'
  +'<span class="what">'
  +(e.is_subagent?'<span class="chip blue">子代理</span> ':'')
  +esc(what)+'</span>'
  +'<span class="tl-meta">'+esc(meta)+'</span>'
  +'<span class="chip '+rc+'">'+rt+'</span>'
  +(detail.length?'<details><summary>详情</summary>'
   +'<div class="detail">'+detail.join('<br>')+'</div></details>'
   :'<span></span>')
  +'</div>'+reconBlock+'</div>';
}
const TL_KINDS={gui:'操作桌面',exec:'执行命令',file:'文件',
 process:'进程',config:'设置',intent:'意图',screenshot:'截图',
 other:'其他'};
function tlKindOf(e){
 if(e.kind==='screenshot'||e.title==='截图')return 'screenshot';
 return TL_KINDS[e.kind]?e.kind:'other';}
function tlAgentOf(e){return e.owner_agent_id||e.agent_id||'';}
function tlFillFilters(r){
 const agents=new Map(),kinds=new Set();
 (r.executions||[]).forEach(e=>{
  const id=tlAgentOf(e);
  if(id)agents.set(id,e.owner_display_name||id);
  kinds.add(tlKindOf(e));});
 (r.confirmations||[]).forEach(c=>{
  if(c.agent_id)agents.set(c.agent_id,
   c.agent_display_name||c.agent_id);});
 const aSel=document.getElementById('tl-agent');
 const kSel=document.getElementById('tl-kind');
 if(aSel){
  if(tlAgent!=='all'&&!agents.has(tlAgent))tlAgent='all';
  aSel.innerHTML='<option value="all">全部 Agent</option>'+
   [...agents].map(([id,name])=>'<option value="'+esc(id)+'"'+
    (id===tlAgent?' selected':'')+'>'+esc(name)+'</option>').join('');
  aSel.value=tlAgent;}
 if(kSel){
  if(tlKind!=='all'&&!kinds.has(tlKind))tlKind='all';
  kSel.innerHTML='<option value="all">全部类型</option>'+
   Object.keys(TL_KINDS).filter(k=>kinds.has(k)).map(k=>
    '<option value="'+k+'"'+(k===tlKind?' selected':'')+'>'+
    TL_KINDS[k]+'</option>').join('');
  kSel.value=tlKind;}}
function setTlAgent(v){tlAgent=v;if(tlData)renderTimeline(tlData);}
function setTlKind(v){tlKind=v;if(tlData)renderTimeline(tlData);}
function renderTimeline(r){
 tlData=r;
 tlFillFilters(r);
 const pending=r.confirmations||[];
 const totals=(r.stats&&r.stats.totals)||{};
 const attn=[];
 if(pending.length)attn.push('待批准 '+pending.length);
 if(totals.pending_reconciliation)attn.push('需要你核对 '+totals.pending_reconciliation+' 条（在下面逐条看现状后确认/作废）');
 document.getElementById('timeline-attention').innerHTML=attn.length
  ?'<p class="attn">'+attn.join(' · ')+'</p>':'';
 const openTasks=(r.tasks||[]).filter(t=>!['completed','cancelled','failed'].includes(t.status)
  &&(tlAgent==='all'||(t.owner_agent_id||t.agent_id)===tlAgent)
  &&tlKind==='all');
 const TL_TASK={registered:'已登记',offered:'待接受',active:'进行中',waiting_user:'等你',stale:'状态过期',needs_reconciliation:'待核对'};
 document.getElementById('task-list').innerHTML=(tlFilter==='all'&&openTasks.length)
  ?'<div class="sect-head"><h2>未收尾</h2></div>'+openTasks.map(t=>
   '<div class="row task-row"><div class="row-main"><div class="label">'+esc(t.title)+'</div>'+
   '<div class="sub">'+esc(t.owner_display_name||'')+' · '+esc(TL_TASK[t.status]||t.status)+'</div></div>'+
   '<div class="row-side"><button class="btn ghost" onclick="closeTask(\''+esc(t.id)+'\')">关闭</button></div></div>').join('')
  :'';
 const cl=document.getElementById('confirm-list');
 const pendingShown=pending.filter(c=>
  (tlAgent==='all'||c.agent_id===tlAgent)&&
  (tlKind==='all'||tlKind==='intent'));
 cl.innerHTML=(tlFilter==='failed'||tlFilter==='recon')?'':pendingShown.map(c=>
  '<div class="need">__ICON_alert__<div class="grow">'+
  '<div class="t">待批准：'+esc(c.agent_display_name||'Agent')+' 的高风险操作</div>'+
  '<div class="d">'+esc(c.summary)+' · '+Math.ceil(c.expires_in_seconds)+' 秒内有效</div></div>'+
  '<div class="row-side"><button class="btn primary" onclick="decideConfirm(\''+c.id+'\',true)">批准</button>'+
  '<button class="btn ghost" onclick="decideConfirm(\''+c.id+'\',false)">拒绝</button></div></div>').join('');
 const el=document.getElementById('timeline-list');
 let rows=r.executions||[];
 if(tlAgent!=='all')rows=rows.filter(e=>tlAgentOf(e)===tlAgent);
 if(tlKind!=='all')rows=rows.filter(e=>tlKindOf(e)===tlKind);
 if(tlFilter==='failed')rows=rows.filter(tlIsFailed);
 if(tlFilter==='recon')rows=rows.filter(tlIsRecon);
 if(tlFilter==='approve')rows=[];
 const cnt=document.getElementById('tl-count');
 if(cnt)cnt.textContent='共 '+rows.length+' 条';
 if(!rows.length){
  el.innerHTML='<div class="empty">'+(tlFilter==='approve'
   ?(pendingShown.length?'':'没有待批准')
   :(tlAgent!=='all'||tlKind!=='all')?'没有符合筛选的记录'
   :tlFilter==='failed'?'没有失败'
   :tlFilter==='recon'?'没有待核对'
   :'还没有记录')+'</div>';
  return;}
 // Fold consecutive screenshots into one line.
 const folded=[];
 rows.forEach(e=>{
  const isShot=e.kind==='screenshot'||e.title==='截图';
  const last=folded[folded.length-1];
  if(isShot&&last&&last.shots){last.shots.push(e);}
  else if(isShot)folded.push({shots:[e]});
  else folded.push({row:e});});
 el.innerHTML=folded.map(f=>{
  if(f.row)return tlRow(f.row);
  const first=f.shots[0];
  if(f.shots.length===1)return tlRow(first);
  return '<div class="tl"><div class="tl-main">'
   +'<input type="checkbox" class="row-check tl-check" value="'
   +f.shots.map(x=>esc(x.id)).join(',')
   +'" onchange="tlSelChanged()" aria-label="选中这一组">'
   +'<time>'+esc(fmtTime(first.started_at))+'</time>'
   +'<span class="who">'+esc(first.owner_display_name||'')+'</span>'
   +'<span class="what">截图</span>'
   +'<span class="tl-meta">共 '+f.shots.length+' 次</span>'
   +'<span class="chip">已折叠</span><span></span></div>'
   +'<details class="folded"><summary>展开每一次</summary>'
   +'<div class="folded-inner">'+f.shots.map(tlRow).join('')
   +'</div></details></div>';
 }).join('');
}
function tlCheckedIds(){
 const ids=[];
 document.querySelectorAll('.tl-check:checked').forEach(c=>
  c.value.split(',').forEach(id=>{if(id)ids.push(id);}));
 return ids;}
function tlSelChanged(){
 const n=tlCheckedIds().length;
 const b=document.getElementById('tl-del-sel');
 if(b){b.disabled=!n;b.textContent=n?'删除选中（'+n+'）':'删除选中';}}
function tlSelectAll(){
 const boxes=[...document.querySelectorAll('.tl-check')];
 const all=boxes.length&&boxes.every(c=>c.checked);
 boxes.forEach(c=>c.checked=!all);tlSelChanged();}
function deleteTlSelected(){
 const ids=tlCheckedIds();if(!ids.length)return;
 ask('删除选中记录','删掉选中的 '+ids.length+
  ' 条时间线记录？进行中和待核对的不会删。删了找不回来。',
  async()=>{
   const r=await api().delete_timeline(ids,false);
   if(r.ok){renderTimeline(r);loadOverview();tlSelChanged();
    toast('已删 '+r.deleted+' 条'+(r.skipped?'，保留 '+r.skipped+' 条待核对/进行中':''));}
   else toast('删除失败'+(r.error?'：'+r.error:''),true);});}
function clearTimeline(){
 ask('清空时间线','删掉全部时间线记录？进行中和待核对的不会删。删了找不回来。',
  async()=>{
   const r=await api().delete_timeline([],true);
   if(r.ok){renderTimeline(r);loadOverview();tlSelChanged();
    toast('已删 '+r.deleted+' 条'+(r.skipped?'，保留 '+r.skipped+' 条待核对/进行中':''));}
   else toast('删除失败'+(r.error?'：'+r.error:''),true);});}
function setTlFilter(f){
 tlFilter=f;
 document.querySelectorAll('#tl-filter button').forEach(b=>
  b.classList.toggle('active',b.dataset.f===f));
 if(tlData)renderTimeline(tlData);}
async function loadTimeline(){
 try{renderTimeline(await api().get_timeline(100));}catch(e){}}
function cleanupTimeline(){
 const sel=document.getElementById('tl-clean-age');
 const label=sel.options[sel.selectedIndex].text;
 ask('删除旧记录','删掉 '+label+' 的时间线记录？进行中和待核对的不会删。删了找不回来。',
  async()=>{
   const r=await api().cleanup_timeline(Number(sel.value));
   if(r.ok){renderTimeline(r);loadOverview();
    toast('已删 '+r.deleted+' 条'+(r.skipped?'，保留 '+r.skipped+' 条待核对/进行中':''));}
   else toast('删除失败'+(r.error?'：'+r.error:''),true);});}
async function decideConfirm(id,approve){
 const r=await api().decide_confirmation(id,approve);
 if(r.ok){renderTimeline(r);loadOverview();
  toast(approve?'已批准，Agent 可执行这一次':'已拒绝');}
 else toast('操作失败'+(r.error?'：'+r.error:''),true);}
async function closeTask(taskId){
 const r=await api().close_task(taskId);
 if(r.ok){renderTimeline(r);loadOverview();toast('已关闭');}
 else toast('操作失败'+(r.error?'：'+r.error:''),true);}
async function reconcileExec(taskId,execId,action){
 const r=await api().reconcile_execution(taskId,execId,action);
 if(r.ok){renderTimeline(r);loadOverview();
  toast(action==='confirm'?'已确认生效':'已作废');}
 else toast('操作失败'+(r.error?'：'+r.error:''),true);}
/* ---------- agents ---------- */
const CAP_LABELS={desktop_gui:'操作桌面',exec:'执行命令',file_read:'读文件',file_write:'写文件',clipboard:'剪贴板',intent_l1:'打开与等待',intent_l2:'填表与复制',l3_request:'高风险确认',agent_admin:'改监听'};
const CAP_DEFAULTS={operate:['desktop_gui','exec','file_read','file_write','clipboard','intent_l1','intent_l2','l3_request','agent_admin'],
 readonly:['file_read','intent_l1']};
function capBoxes(prefix,caps){
 return Object.keys(CAP_LABELS).map(k=>
  '<label class="cap-row"><span class="cap-name">'+CAP_LABELS[k]+
  '</span><span class="switch"><input type="checkbox" id="'+
  prefix+'-'+k+'" '+(caps[k]?'checked':'')+'><i></i></span></label>'
 ).join('');}
function readCaps(prefix){
 const caps={};
 Object.keys(CAP_LABELS).forEach(k=>{
  caps[k]=document.getElementById(prefix+'-'+k).checked;});
 return caps;}
function agentRow(a){
 const tierChip=a.enabled?'<span class="chip '+(a.tier==='readonly'?'':'blue')+'">'
    +(a.tier==='readonly'?'只读':'可操作')+'</span>'
  :'<span class="chip bad">已停用</span>';
 const act=a.derived_activity;
 const sub=(act&&act.is_subagent)?'子代理操作中 · ':'';
 const doing=a.current_task?sub+a.current_task.title
  :act&&act.state==='running'?sub+'正在'+(act.intent||act.title||'操作')
  :act&&act.state==='recent'?sub+(act.intent||act.title||'操作'):'';
 const metaR=[a.holds_gui_lease?'正在用桌面':'',
  agoText(a.last_seen_age_seconds)].filter(Boolean).join(' · ');
 const binds=a.device_bindings||[];
 const vc=a.virtual_clipboard||{};
 const subParts=binds.length?binds.map(b=>'<span>已绑定设备 '
   +esc(b.device_name||b.ip)
   +' <button class="btn ghost row-del" onclick="askUnbind(\''+esc(b.ip)+'\')">解除绑定</button></span>')
  :['<span class="warn">还没有绑定设备</span>'];
 if(vc.chars)subParts.push('<span>剪贴板 '+vc.chars+' 字'
  +' <button class="btn ghost" onclick="clearVClip(\''+a.agent_id+'\')">清空</button></span>');
 const bindLine='<div class="agent-line2">'+subParts.join('')+'</div>';
 const vcLine='';
 return '<div class="agent"><div class="agent-line1">'
  +'<span class="adot" style="background:'+esc(a.color||'#64748b')+'"></span>'
  +'<span class="name">'+esc(a.display_name)+'</span>'+tierChip
  +'<span class="meta-r">'+esc(metaR)+'</span></div>'
  +(doing?'<div class="agent-line2">'+esc(doing)+'</div>':'')
  +bindLine+vcLine+identityCard(a)+'</div>';}
function identityCard(a){
 const caps=a.capabilities||{};
 const expiry=a.expires_at?a.expires_at.slice(0,16):'';
 const field=(label,inner)=>'<div><label class="field-label">'
  +label+'</label>'+inner+'</div>';
 return '<details class="fold"><summary>详细设置</summary><div class="ds">'+
  '<div class="ds-group"><div class="ds-title">基本</div>'+
  '<div class="form-grid">'+
  field('显示名','<input id="name-'+a.agent_id+'" class="text-input" value="'+
   esc(a.display_name)+'">')+
  field('档位','<select id="tier-'+a.agent_id+'" class="text-input">'+
   '<option value="operate"'+(a.tier==='operate'?' selected':'')+'>可操作</option>'+
   '<option value="readonly"'+(a.tier==='readonly'?' selected':'')+'>只读</option></select>')+
  '</div></div>'+
  '<div class="ds-group"><div class="ds-title">能做什么</div>'+
  '<div class="caps">'+capBoxes('cap-'+a.agent_id,caps)+'</div></div>'+
  '<div class="ds-group"><div class="ds-title">限制</div>'+
  '<div class="form-grid">'+
  field('到期（不填 = 不过期）','<input id="expiry-'+a.agent_id+
   '" type="datetime-local" class="text-input" value="'+esc(expiry)+'">')+
  field('只允许这些 IP（不填 = 内网都行）','<input id="ips-'+a.agent_id+
   '" class="text-input" spellcheck="false" value="'+
   esc((a.allowed_ips||[]).join(' '))+'">')+
  '</div></div>'+
  '<div class="ds-group"><div class="ds-title">SSH 公钥</div>'+
  '<div class="sub">导入后这个 Agent 能用自己的私钥 SSH 登录这台电脑。只粘贴公钥（ssh-ed25519 开头那一行），不要私钥。</div>'+
  ((a.ssh_keys||[]).length?(a.ssh_keys||[]).map(k=>
   '<div class="ssh-key"><div>'+esc(k.type)+
   ' <button class="btn danger" onclick="askRemoveSshKey(\''+
   a.agent_id+'\',\''+esc(k.fingerprint)+'\')">移除</button></div>'+
   '<div class="fp">'+esc(k.fingerprint)+'</div></div>').join('')
   :'<div class="sub">还没有导入公钥</div>')+
  '<textarea id="sshkey-'+a.agent_id+'" class="ssh-input" rows="2" '+
  'spellcheck="false" placeholder="ssh-ed25519 AAAA…"></textarea>'+
  '<div class="stack"><button class="btn ghost" '+
  'onclick="askImportSshKey(\''+a.agent_id+'\',\''+
  esc(a.display_name)+'\')">导入公钥</button></div></div>'+
  '<div class="ds-actions">'+
  '<button class="btn primary" onclick="saveAgentCard(\''+a.agent_id+'\')">保存</button>'+
  (a.holds_gui_lease?'<button class="btn ghost" onclick="forceRelease(\''+a.agent_id+'\')">释放桌面租约</button>':'')+
  '<span class="spacer"></span>'+
  (a.enabled?'<button class="btn danger" onclick="askRevokeAgent(\''+a.agent_id+'\',\''+esc(a.display_name)+'\')">停用</button>':'')+
  '<button class="btn danger" onclick="askDeleteAgent(\''+a.agent_id+'\',\''+esc(a.display_name)+'\')">删除 Agent</button>'+
  '</div></div></details>';}
let devicePending=[];
function deviceRow(d,i,agents){
 const opts=agents.filter(a=>a.enabled).map(a=>
  '<option value="'+esc(a.agent_id)+'"'+
  (a.agent_id===d.claimed_agent_id?' selected':'')+'>'+
  esc(a.display_name)+'（'+esc(a.agent_id)+'）</option>').join('');
 return '<div class="agent"><div class="agent-line1">'+
  '<span class="name">'+esc(d.device_name||'未命名设备')+'</span>'+
  '<span class="chip warn">待批准</span><span class="spacer"></span>'+
  '<button class="btn ghost danger" onclick="rejectDevice('+i+')">拒绝</button></div>'+
  '<div class="agent-line2">'+esc(d.ip)+
  (d.claimed_agent_id?' · 自称 '+esc(d.claimed_agent_id):'')+
  ' · 申请 '+d.count+' 次</div>'+
  '<div class="agent-line2">这台设备想接入。选一种方式批准：</div>'+
  '<div class="approve-grid">'+
  '<div class="approve-opt"><h3>新建 Agent</h3>'+
  '<div class="sub">第一次接入选这个。填名字、勾好能做什么，点新建并绑定。</div>'+
  '<div class="form-grid stack">'+
  '<div><label class="field-label">ID</label>'+
  '<input id="dev-new-id-'+i+'" class="text-input" spellcheck="false" value="'+esc(d.claimed_agent_id||'')+'"></div>'+
  '<div><label class="field-label">显示名</label>'+
  '<input id="dev-new-name-'+i+'" class="text-input" value="'+esc(d.device_name||'')+'"></div></div>'+
  '<div class="stack"><label class="field-label">档位</label>'+
  '<select id="dev-new-tier-'+i+'" class="text-input" onchange="deviceTier('+i+')">'+
  '<option value="operate">可操作</option>'+
  '<option value="readonly">只读</option></select></div>'+
  '<div class="caps" id="dev-caps-'+i+'">'+
  capBoxes('devcap'+i,Object.fromEntries(Object.keys(CAP_LABELS).map(k=>[k,true])))+'</div>'+
  '<div class="stack"><button class="btn primary" onclick="approveDeviceNew('+i+')">新建并绑定</button></div></div>'+
  '<div class="approve-opt"><h3>绑定已有 Agent</h3>'+
  '<div class="sub">这台设备本来就是下面某个 Agent（换了设备、重新申请）选这个。</div>'+
  (opts?'<div class="stack"><label class="field-label">绑定到</label>'+
   '<select id="dev-agent-'+i+'" class="text-input">'+opts+'</select></div>'+
   '<div class="stack"><button class="btn primary" onclick="approveDevice('+i+')">绑定到这个 Agent</button></div>'
   :'<div class="sub stack">还没有已有 Agent，用左边新建。</div>')+
  '</div></div></div>';}
function deviceTier(i){
 const tier=document.getElementById('dev-new-tier-'+i).value;
 const on=CAP_DEFAULTS[tier]||[];const caps={};
 Object.keys(CAP_LABELS).forEach(k=>caps[k]=on.includes(k));
 document.getElementById('dev-caps-'+i).innerHTML=capBoxes('devcap'+i,caps);}
function renderDevices(r){
 devicePending=r.device_pending||[];
 const rej=r.device_rejected||[];
 const sect=document.getElementById('device-sect');
 const el=document.getElementById('device-list');
 if(!sect||!el)return;
 sect.hidden=!(devicePending.length||rej.length);
 el.innerHTML=devicePending.map((d,i)=>deviceRow(d,i,r.agents||[])).join('')
  +rej.map(d=>'<div class="agent"><div class="agent-line1">'+
   '<span class="name">'+esc(d.device_name||d.ip)+'</span>'+
   '<span class="chip bad">已拒绝</span><span class="spacer"></span>'+
   '<button class="btn ghost" onclick="clearRejection(\''+esc(d.ip)+'\')">允许重新申请</button></div>'+
   '<div class="agent-line2">'+esc(d.ip)+'</div></div>').join('');}
async function approveDevice(i){
 const d=devicePending[i];if(!d)return;
 const agentId=document.getElementById('dev-agent-'+i).value;
 const r=await api().approve_device(d.ip,agentId,d.device_name||'');
 if(r.ok){renderAgents(r);loadOverview();toast('已绑定');}
 else toast('绑定失败：'+(r.error||''),true);}
async function approveDeviceNew(i){
 const d=devicePending[i];if(!d)return;
 const id=document.getElementById('dev-new-id-'+i).value.trim();
 const name=document.getElementById('dev-new-name-'+i).value.trim();
 if(!id){toast('先填 Agent ID',true);return;}
 const r=await api().approve_device_new(d.ip,id,name||id,
  document.getElementById('dev-new-tier-'+i).value,
  readCaps('devcap'+i),d.device_name||'');
 if(r.ok){renderAgents(r);loadOverview();toast('已新建并绑定');}
 else toast('绑定失败：'+(r.error||''),true);}
async function rejectDevice(i){
 const d=devicePending[i];if(!d)return;
 const r=await api().reject_device(d.ip,d.device_name||'');
 if(r.ok){renderAgents(r);loadOverview();toast('已拒绝');}
 else toast('操作失败：'+(r.error||''),true);}
function askUnbind(ip){
 ask('解除设备绑定','解除后这台设备没有任何权限，要重新申请绑定并经你批准。',async()=>{
  const r=await api().unbind_device(ip);
  if(r.ok){renderAgents(r);toast('已解除绑定');}
  else toast('操作失败：'+(r.error||''),true);});
 document.getElementById('m-ok').className='btn danger-solid';}
async function clearRejection(ip){
 const r=await api().clear_device_rejection(ip);
 if(r.ok){renderAgents(r);toast('已允许重新申请');}
 else toast('操作失败：'+(r.error||''),true);}
function renderAgents(r){
 const el=document.getElementById('agent-list');
 if(!el||!r)return;
 el.innerHTML=(r.agents||[]).map(a=>agentRow(a)).join('')
  ||'<div class="empty">还没有 Agent</div>';
 renderDevices(r);}
async function clearVClip(id){
 const r=await api().clear_virtual_clipboard(id);
 if(r.ok){renderAgents(r);toast('虚拟剪贴板已清空');}}
async function loadAgents(){
 try{renderAgents(await api().get_agents());}catch(e){}}
function askRevokeAgent(id,name){
 ask('停用 '+name,'该 Agent 立即停用、设备绑定解除、桌面租约释放。之后重新批准它的设备绑定即可恢复。',async()=>{
  const r=await api().revoke_agent(id);
  if(r.ok){renderAgents(r);toast('已停用');}
  else toast('停用失败',true);});
 document.getElementById('m-ok').className='btn danger-solid';}
async function forceRelease(id){
 const r=await api().force_release_lease(id);
 if(r.ok){renderAgents(r);toast('租约已释放');}}
async function saveAgentCard(id){
 const expiry=document.getElementById('expiry-'+id).value;
 const r=await api().update_agent_card(id,
  document.getElementById('name-'+id).value,
  document.getElementById('tier-'+id).value,readCaps('cap-'+id),
  expiry?new Date(expiry).toISOString():'',
  document.getElementById('ips-'+id).value);
 if(r.ok){renderAgents(r);toast('详细设置已保存');}
 else toast('保存失败：'+(r.error||''),true);}
function askImportSshKey(id,name){
 const box=document.getElementById('sshkey-'+id);
 const pub=(box?box.value:'').trim();
 if(!pub){toast('先粘贴公钥',true);return;}
 if(pub.includes('PRIVATE KEY')){toast('这是私钥，不要粘贴。只要公钥那一行',true);return;}
 ask('导入 SSH 公钥','把这把公钥导入后，'+name+
  ' 就能用对应的私钥 SSH 登录这台电脑（管理员权限）。确认是它本人的公钥再导入。',
  async()=>{
   const r=await api().import_ssh_key(id,pub);
   if(r.ok){renderAgents(r);toast('公钥已导入');}
   else toast('导入失败：'+(r.error||''),true);});}
function askRemoveSshKey(id,fingerprint){
 ask('移除 SSH 公钥','移除后这把钥匙就不能再 SSH 登录了。指纹：'+fingerprint,
  async()=>{
   const r=await api().remove_ssh_key(id,fingerprint);
   if(r.ok){renderAgents(r);toast('公钥已移除');}
   else toast('移除失败：'+(r.error||''),true);});
 document.getElementById('m-ok').className='btn danger-solid';}
function askDeleteAgent(id,name){
 ask('删除 '+name,'注册表里这一行和它的设备绑定全部删除，无法恢复。一般停用就够，删除只用于测试/临时 Agent。',async()=>{
  const r=await api().delete_agent(id);
  if(r.ok){renderAgents(r);toast('已删除');}
  else toast('删除失败',true);});
 document.getElementById('m-ok').className='btn danger-solid';}
async function exportKit(){const r=await api().export_agentkit();
 toast(r.ok?'已导出到交换文件夹':'导出失败',!r.ok);}
/* ---------- mailbox ---------- */
const MAIL_TYPE={note:'留言',request:'请求',handover:'交接',blocked:'阻塞',done:'完成'};
const MAIL_STATUS={open:'未读',acked:'已读',resolved:'已解决'};
const DELEG_STATE={offered:'委派等待接受',accepted:'委派已接受',
 declined:'委派已拒绝',done:'委派已完成',completed:'委派已完成'};
let mailFilter='all',mailCache=null;
function setMailFilter(f){mailFilter=f;
 document.querySelectorAll('#mail-filter button').forEach(b=>
  b.classList.toggle('active',b.dataset.f===f));
 if(mailCache)renderMailbox(mailCache);}
async function exportMailboxMd(){
 const r=await api().export_mailbox_md();
 if(r.ok)toast('已导出 '+r.count+' 条到 '+r.path);
 else if(!r.cancelled)toast('导出失败：'+(r.error||''),true);}
async function loadMailbox(){
 try{renderMailbox(await api().get_mailbox(),true);}catch(e){}}
function growCompose(t){t.style.height='auto';
 t.style.height=Math.min(t.scrollHeight,120)+'px';}
function replyMail(id,name){
 const sel=document.getElementById('mail-to');
 if(sel&&[...sel.options].some(o=>o.value===id))sel.value=id;
 const box=document.getElementById('mail-body');
 box.placeholder='回复 '+name+'…';box.focus();}
function renderMailbox(r,scrollBottom){
 if(!r)return;
 mailCache=r;
 const all=[...(r.messages||[])].reverse(); /* 旧→新，像聊天 */
 const isUnread=m=>m.status==='open'&&
  !Object.keys(m.read_by||{}).length;
 const unreadN=all.filter(isUnread).length;
 const cnt=document.getElementById('mail-count');
 if(cnt)cnt.textContent=unreadN?unreadN+' 条未读':'共 '+all.length+' 条';
 const q=(document.getElementById('mail-q')?.value||'').trim().toLowerCase();
 let msgs=mailFilter==='unread'?all.filter(isUnread):all;
 if(q)msgs=msgs.filter(m=>((m.body||'')+' '+(m.from_display_name||'')+
  ' '+(m.to_display_name||'')).toLowerCase().includes(q));
 const sel=document.getElementById('mail-to');
 if(sel&&r.agents){const cur=sel.value;
  sel.innerHTML='<option value="all">全部</option>'
   +r.agents.map(a=>
   '<option value="'+esc(a.agent_id)+'">'+esc(a.display_name)+'</option>').join('');
  if(cur&&[...sel.options].some(o=>o.value===cur))sel.value=cur;}
 const el=document.getElementById('mail-list');
 if(!el)return;
 const nearBottom=el.scrollHeight-el.scrollTop-el.clientHeight<80;
 el.innerHTML=msgs.length?msgs.map(m=>{
  const unread=isUnread(m);
  const deleg=m.delegation?(DELEG_STATE[m.delegation.state]||'委派'):'';
  const acts='<span class="acts">'
   +(m.from_agent_id!=='owner'
    ?'<button class="btn ghost" onclick="event.stopPropagation();replyMail(\''
     +esc(m.from_agent_id)+'\',\''+esc(m.from_display_name)+'\')">回复</button>':'')
   +(m.status!=='resolved'
    ?'<button class="btn ghost" onclick="event.stopPropagation();resolveMail(\''+m.id+'\')">标已解决</button>':'')
   +'<button class="btn ghost row-del" onclick="event.stopPropagation();deleteMail([\''+m.id+'\'])">删除</button></span>';
  const foot=[m.redacted?'含疑似密钥，已打码':'',deleg]
   .filter(Boolean).join(' · ');
  return '<div class="mail" onclick="openMailDetail(\''+m.id+'\')">'
   +'<input type="checkbox" class="row-check mail-check" value="'+esc(m.id)
   +'" onclick="event.stopPropagation()" onchange="mailSelChanged()" aria-label="选中这条">'
   +(unread?'<span class="unread-dot"></span>':'')
   +'<div class="grow">'
   +'<div class="head">'+esc(m.from_display_name)+' → '+esc(m.to_display_name)
   +'<span class="chip">'+esc(MAIL_TYPE[m.type]||'留言')+'</span>'
   +'<span class="chip '+(unread?'blue':m.status==='resolved'?'ok':'')+'">'
   +esc(MAIL_STATUS[m.status]||m.status)+'</span>'
   +'<time>'+esc(fmtTime(m.created_at))+'</time>'+acts+'</div>'
   +'<div class="body">'+esc(m.body)+'</div>'
   +(foot?'<div class="foot">'+esc(foot)+'</div>':'')
   +'</div></div>';
 }).join(''):'<div class="empty">'+(q?'没找到'
  :mailFilter==='unread'?'没有未读':'还没有留言')+'</div>';
 if(scrollBottom||nearBottom)el.scrollTop=el.scrollHeight;}
async function ownerSendMail(){
 const to=document.getElementById('mail-to').value;
 const box=document.getElementById('mail-body');
 const body=box.value.trim();
 if(!body){toast('先写内容',true);box.focus();return;}
 const r=await api().owner_send_mail(to,body,'note');
 if(r.ok){box.value='';growCompose(box);box.placeholder='写点什么…';
  renderMailbox(r,true);loadOverview();toast('已发送');box.focus();}
 else toast('发送失败：'+(r.error||''),true);}
async function resolveMail(id){
 const r=await api().resolve_mail(id);
 if(r.ok){renderMailbox(r);loadOverview();}}
let mailDetailId=null;
function mailSelChanged(){
 const n=document.querySelectorAll('.mail-check:checked').length;
 const b=document.getElementById('mail-del-sel');
 if(b){b.disabled=!n;b.textContent=n?'删除选中（'+n+'）':'删除选中';}}
function deleteMail(ids){
 if(!ids.length)return;
 ask('删除留言','删掉这 '+ids.length+' 条留言？删了找不回来，Agent 那边也看不到了。',
  async()=>{
   const r=await api().delete_mail(ids);
   if(r.ok){closeMailDetail();renderMailbox(r);loadOverview();
    mailSelChanged();toast('已删 '+r.deleted+' 条');}
   else toast('删除失败'+(r.error?'：'+r.error:''),true);});}
function deleteMailSelected(){
 deleteMail([...document.querySelectorAll('.mail-check:checked')]
  .map(c=>c.value));}
function openMailDetail(id){
 const m=((mailCache&&mailCache.messages)||[]).find(x=>x.id===id);
 if(!m)return;
 mailDetailId=id;
 document.getElementById('md-title').textContent=
  m.from_display_name+' → '+m.to_display_name;
 document.getElementById('md-meta').textContent=
  (MAIL_TYPE[m.type]||'留言')+' · '+
  (MAIL_STATUS[m.status]||m.status)+' · '+fmtTime(m.created_at)+
  (m.redacted?' · 含疑似密钥，已打码':'');
 document.getElementById('md-body').textContent=m.body||'';
 const reply=document.getElementById('md-reply');
 reply.style.display=m.from_agent_id==='owner'?'none':'';
 reply.onclick=()=>{closeMailDetail();
  replyMail(m.from_agent_id,m.from_display_name);};
 document.getElementById('md-delete').onclick=()=>deleteMail([id]);
 document.getElementById('mail-detail').style.display='flex';}
document.addEventListener('keydown',e=>{
 if(e.key==='Escape')closeMailDetail();});
function closeMailDetail(){
 mailDetailId=null;
 const e=document.getElementById('mail-detail');
 if(e)e.style.display='none';}
/* ---------- chrome: toast/modal/state ---------- */
let toastTimer=null;
function toast(t,isError){const e=document.getElementById('toast');
 e.textContent=t;e.className='show'+(isError?' error':'');
 clearTimeout(toastTimer);
 toastTimer=setTimeout(()=>{e.className='';},isError?4200:2200);}
function ask(title,text,cb){
 const ok=document.getElementById('m-ok');
 ok.textContent='确定';ok.className='btn primary';
 document.getElementById('m-cancel').textContent='取消';
 document.getElementById('m-text').className='';
 document.getElementById('m-title').textContent=title;
 document.getElementById('m-text').textContent=text;modalCb=cb;
 document.getElementById('modal').classList.add('show');}
function closeModal(){document.getElementById('modal').classList.remove('show');}
document.getElementById('m-ok').onclick=()=>{closeModal();if(modalCb)modalCb();};
function showExit(){ask('退出 FastMesh','退出将停止后台服务，Agent 将无法再操作这台电脑。',
 ()=>api().exit_app());
 document.getElementById('m-ok').className='btn danger-solid';}
function setText(id,t){const e=document.getElementById(id);
 if(e&&e.textContent!==t)e.textContent=t;}
function setChecked(id,v){const e=document.getElementById(id);
 if(e&&e.checked!==!!v)e.checked=!!v;}
function apply(s){
 setText('about-ver','版本 '+s.version);
 setText('logo-ver','v'+s.version);
 if(!busy){
  const dot=document.getElementById('dot');
  const cls='dot'+(s.running?' on':'');
  if(dot.className!==cls)dot.className=cls;
  setText('status',s.running?'运行中':'已停止');
 }
 const pid=document.getElementById('m-pid');
 pid.hidden=true;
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
 setChecked('ov-badge',s.overlay_badge);
 setChecked('ov-takeover',s.takeover_pause);
 setChecked('ov-resume-req',s.resume_request);
 const host=document.getElementById('host');
 if(document.activeElement!==host&&host.value!==s.host)host.value=s.host;
 const ex=document.getElementById('exchange-dir');
 if(ex&&document.activeElement!==ex&&s.exchange_dir&&
  ex.value!==s.exchange_dir)ex.value=s.exchange_dir;
 const ips=document.getElementById('ips');
 const ipsText=s.allowed_ips.join('\n');
 if(document.activeElement!==ips&&ips.value!==ipsText)ips.value=ipsText;
}
async function refresh(){if(busy||document.hidden)return;
 try{apply(await api().get_state());}catch(e){}
 loadOverview();
 if(document.getElementById('page-home').classList.contains('active'))
  loadHomeEvents();
 if(document.getElementById('page-listeners').classList.contains('active'))
  loadListeners();}
const ACT_UI={start_service:['btn-start','正在启动…','已启动'],
 stop_service:['btn-stop','正在停止…','已停止'],
 restart_service:['btn-restart','正在重启…','已重启']};
async function act(name){if(busy)return;
 const [btnId,doing,done]=ACT_UI[name]||[null,'处理中…','完成'];
 busy=true;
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
 if(!r.ok){el.checked=!el.checked;toast(r.error||'设置失败',true);}
 else toast(el.checked?'开机自启已开启':'开机自启已关闭');}
async function setAutoUpdate(el){const r=await api().set_auto_update(el.checked);
 if(r.ok){autoUpdate=el.checked;
  toast(el.checked?'已开启自动检查更新':'已关闭自动检查更新');}
 else{el.checked=!el.checked;toast('设置失败',true);}}
async function pickExchange(){
 const r=await api().pick_exchange_folder();
 if(r.ok)document.getElementById('exchange-dir').value=r.path;
 else if(!r.cancelled)toast('选择失败'+(r.error?'：'+r.error:''),true);}
async function saveExchange(){
 const r=await api().save_exchange_dir(
  document.getElementById('exchange-dir').value);
 if(r.ok){document.getElementById('exchange-dir').value=r.exchange_dir;
  toast('已保存，文件夹已备好');}
 else toast(r.error||'保存失败',true);}
async function saveNetwork(){
 const r=await api().save_network(
  document.getElementById('host').value,
  document.getElementById('ips').value);
 if(!r.ok){toast(r.error||'保存失败',true);return;}
 if(r.running)ask('网络设置','已保存。现在重启服务使其生效吗？',
  ()=>act('restart_service'));
 else toast('已保存，启动服务后生效');}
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
/* ---------- logs ---------- */
function renderLog(){
 const q=document.getElementById('log-q').value.trim().toLowerCase();
 const lv=document.getElementById('log-level').value;
 const all=logLines.filter(t=>(!lv||t.includes(' '+lv+' ')||t.includes('['+lv+']'))
  &&(!q||t.toLowerCase().includes(q)));
 const rows=all.slice(-300);
 const e=document.getElementById('log');
 e.innerHTML=rows.length?rows.map(t=>{
  const m=t.match(/\b(DEBUG|INFO|WARNING|ERROR|CRITICAL)\b/);
  const d=document.createElement('div');
  d.className='ln'+(m?' lv-'+m[1]:'');d.textContent=t;return d.outerHTML;
 }).join(''):'<div class="empty">没有匹配的日志</div>';
 document.getElementById('log-count').textContent=
  all.length+' 行';
 e.scrollTop=e.scrollHeight;}
function clearLogs(){
 ask('清空日志','清掉全部日志文件？服务会继续写新日志，旧的找不回来。',
  async()=>{
   const r=await api().clear_logs();
   if(r.ok){logLines=[];renderLog();toast('日志已清空');}
   else toast('清空失败'+(r.error?'：'+r.error:''),true);});}
async function loadLog(){const t=await api().get_log();
 logLines=t?t.split(/\r?\n/).filter(x=>x.trim()):[];renderLog();}
/* ---------- update check ---------- */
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

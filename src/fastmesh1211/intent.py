"""Intent lanes: semantic capabilities, server-side risk lanes (0.10.32).

Standardisation exists so the PC can do deterministic work locally
from a stated intent, not to make the agent perform ceremony.
Three lanes, classified SERVER-side from the capability registry
plus resolved context — the agent cannot downgrade itself:

- L1 small, reversible, semantically explicit intents
  (open_app_and_wait / focus_window / wait_for / observe_readonly):
  semantic macros with auto-verify + structured diff.
- L2 normal writes (fill_form without submit, copy_reply,
  activate_element). Since 0.10.38 NO lane needs a registered
  Task: the server auto-creates the Operation before execution
  (task optional, wrong task_id rejected never downgraded).
  Lanes now classify risk/verification only, not ceremony.
  Generic click/type are NEVER L1 — a click's meaning depends
  on context (tab switch vs submit payment).
- L3 high-risk semantics (submit/pay/delete/send keywords in the
  resolved element/field names or stated label — a backstop, the
  real boundary is that only registered capabilities enter L1):
  owner confirmation bound to the exact params hash. The agent
  creates a confirmation request; only the owner approves it in
  the local panel (there is deliberately no HTTP approve route —
  an agent must not approve its own high-risk action).
  Changed params, expiry, denial or reuse all reject.

Unknown intents are denied by default (use a registered
capability or generic ops). Capability registry ships with the service
version; no separate governance platform for a single-owner tool.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import __version__, clipboard, win_input
from .activity import manager as activity
from .activity import user_takeover_error
from .core import logger, settings
from .lifecycle import gui_serial
from .protocol import (
    intent_from_headers,
    sanitize_text,
    slim_result,
    wants_detail,
)
from .protocol import store as protocol_store
from .security import identity_from_request, require_auth
from .windows import enum_windows

router = APIRouter()
AUTH = [Depends(require_auth)]

# ---------------------------------------------------------- registry
# id -> capability contract. lane is the BASE lane; semantic
# escalation can raise L2 -> L3 at resolve time, never lower.
CAPABILITIES: dict[str, dict] = {
    "open_app_and_wait": {
        "version": 1, "lane": "L1", "mutating": True,
        "side_effects": ["launch_app", "foreground_window"],
        "timeout_default": 15, "timeout_max": 60,
        "verify_contract": "window matching app/title appears",
        "description": "Open an installed app by name (Start Menu/"
                       "Desktop shortcut or App Paths exe, no args) "
                       "and wait locally for its window.",
    },
    "focus_window": {
        "version": 1, "lane": "L1", "mutating": True,
        "side_effects": ["foreground_window"],
        "timeout_default": 5, "timeout_max": 15,
        "verify_contract": "target window is foreground",
        "description": "Restore/foreground a window by hwnd/"
                       "title_contains/process.",
    },
    "wait_for": {
        "version": 1, "lane": "L1", "mutating": False,
        "side_effects": [],
        "timeout_default": 30, "timeout_max": 120,
        "verify_contract": "condition met or honest timeout",
        "description": "Long-poll a desktop condition locally.",
    },
    "observe_readonly": {
        "version": 1, "lane": "L1", "mutating": False,
        "side_effects": [],
        "timeout_default": 10, "timeout_max": 30,
        "verify_contract": "structured state returned",
        "description": "Read-only snapshot/windows/elements scope.",
    },
    "fill_form": {
        "version": 1, "lane": "L2", "mutating": True,
        "side_effects": ["set_field_values"],
        "timeout_default": 15, "timeout_max": 60,
        "verify_contract": "each field value read back equal; "
                           "never submits",
        "description": "Fill named fields in a window (accessible "
                       "name/automation_id), verify values, stop "
                       "on ambiguity. No submit.",
    },
    "copy_reply": {
        "version": 1, "lane": "L2", "mutating": True,
        "side_effects": ["click_copy_button", "clipboard"],
        "timeout_default": 10, "timeout_max": 30,
        "verify_contract": "clipboard sequence changed; previous "
                           "clipboard restored only if unchanged "
                           "since the copy, else refuse overwrite",
        "description": "Click a chat reply's copy button and "
                       "return the full clipboard text safely.",
    },
    "activate_element": {
        "version": 1, "lane": "L2", "mutating": True,
        "side_effects": ["invoke_element"],
        "timeout_default": 10, "timeout_max": 30,
        "verify_contract": "optional verify postcondition; "
                           "high-risk element semantics escalate "
                           "to L3 owner confirmation",
        "description": "Invoke a named UI element in a window "
                       "(semantic click; generic coordinates "
                       "stay task-only generic ops).",
    },
}

HIGH_RISK_KEYWORDS = (
    "submit", "pay", "payment", "checkout", "purchase", "delete",
    "remove permanently", "send message", "send now", "transfer",
    "place order", "confirm order", "confirm payment",
    "提交", "支付", "付款", "删除", "发送", "购买", "下单",
    "转账", "确认订单", "确认付款", "确认提交", "确认删除",
    "确认发送", "立即支付", "去结算",
)
# Bare "send"/"remove" only count as whole-ish words to avoid
# matching "sender"/"removed items" labels.
_HIGH_RISK_WORDS = ("send", "remove")


def high_risk_hits(texts) -> list[str]:
    hits = []
    for text in texts or []:
        low = str(text or "").lower()
        for kw in HIGH_RISK_KEYWORDS:
            if kw in low and kw not in hits:
                hits.append(kw)
        words = {w.strip(".,:;!?()[]{}<>\"'") for w in low.split()}
        for tok in _HIGH_RISK_WORDS:
            if tok in words and tok not in hits:
                hits.append(tok)
    return hits


def _param_texts(cap_id: str, params: dict) -> list[str]:
    texts = [params.get("label"), params.get("action_label")]
    if cap_id == "fill_form":
        for f in params.get("fields") or []:
            if isinstance(f, dict):
                texts += [f.get("name"), f.get("automation_id")]
    if cap_id in ("activate_element", "copy_reply"):
        el = params.get("element") or params.get("button") or {}
        if isinstance(el, dict):
            texts += [el.get("name"), el.get("automation_id")]
    return [t for t in texts if t]


def classify(cap_id: str, params: dict,
             resolved_names=None) -> tuple[str, list[str]]:
    """(lane, escalation_reasons). Server-side only; params may
    not carry a lane — a stated lower lane is ignored."""
    cap = CAPABILITIES[cap_id]
    lane = cap["lane"]
    reasons: list[str] = []
    if lane == "L2":
        hits = high_risk_hits(_param_texts(cap_id, params)
                              + list(resolved_names or []))
        if hits:
            lane = "L3"
            reasons = [f"high-risk semantics: {', '.join(hits)}"]
    return lane, reasons


def params_hash(cap_id: str, params: dict) -> str:
    canonical = json.dumps({"intent": cap_id, "params": params},
                           ensure_ascii=False, sort_keys=True,
                           default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _summary(cap_id: str, params: dict) -> str:
    """Owner-visible confirmation summary. Field VALUES are never
    stored or shown — names and lengths only."""
    parts = [cap_id]
    win = params.get("window") or {}
    if isinstance(win, dict) and win.get("title_contains"):
        parts.append(f"window~{sanitize_text(win['title_contains'], 60)}")
    if params.get("app") or params.get("program"):
        parts.append(f"app={sanitize_text(params.get('app') or params.get('program'), 60)}")
    el = params.get("element") or params.get("button") or {}
    if isinstance(el, dict) and (el.get("name")
                                 or el.get("automation_id")):
        parts.append("element=" + sanitize_text(
            el.get("name") or el.get("automation_id"), 60))
    if cap_id == "fill_form":
        fields = []
        for f in params.get("fields") or []:
            if isinstance(f, dict):
                fields.append(
                    f"{sanitize_text(f.get('name') or f.get('automation_id') or '?', 40)}"
                    f"({len(str(f.get('value') or ''))} chars)")
        if fields:
            parts.append("fields: " + ", ".join(fields))
    if params.get("label"):
        parts.append(sanitize_text(params["label"], 80))
    return sanitize_text(" · ".join(parts), 300)


# ------------------------------------------------------ confirmations
class ConfirmationStore:
    """L3 owner confirmations bound to exact params hash.

    Created over HTTP by the agent; approved/denied ONLY through
    the local panel bridge (same file, other process — mtime
    reload like the protocol store). Raw params are never stored,
    only their hash + a sanitized summary."""

    def __init__(self, data_dir=None):
        self._dir = data_dir
        self._lock = threading.RLock()
        self._items: dict[str, dict] = {}
        self._loaded = False
        self._mtime = None

    @property
    def _path(self):
        base = self._dir if self._dir is not None else settings.data_dir
        return base / "confirmations.json"

    def _ensure_loaded(self) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except Exception:
            mtime = None
        if self._loaded and mtime == self._mtime:
            return
        self._loaded = True
        self._mtime = mtime
        self._items = {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return
        items = raw.get("confirmations") if isinstance(raw, dict) \
            else None
        if isinstance(items, dict):
            self._items = {k: v for k, v in items.items()
                           if isinstance(v, dict)}

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(
                {"confirmations": self._items}, ensure_ascii=False),
                encoding="utf-8")
            tmp.replace(self._path)
            try:
                self._mtime = self._path.stat().st_mtime
            except Exception:
                pass
        except Exception:
            logger.exception("intent: failed to persist confirmations")

    @staticmethod
    def _public(item: dict, now: float) -> dict:
        status = item["status"]
        if status == "pending" and now > item["expires_at"]:
            status = "expired"
        return {
            "id": item["id"], "intent": item["intent"],
            "summary": item["summary"], "status": status,
            "params_hash": item["params_hash"],
            "task_id": item.get("task_id"),
            "agent_id": item.get("agent_id"),
            "agent_display_name": item.get("agent_display_name", ""),
            "created_at": item["created_at"],
            "expires_at": item["expires_at"],
            "expires_in_seconds": max(
                0, round(item["expires_at"] - now, 1)),
            "decided_at": item.get("decided_at"),
        }

    def create(self, cap_id: str, params: dict,
               task_id: str | None = None,
               ttl_seconds: float = 180,
               now: float | None = None,
               agent_id: str | None = None,
               agent_display_name: str = "") -> dict:
        now = time.time() if now is None else now
        ttl = max(10.0, min(600.0, float(ttl_seconds)))
        item = {
            "id": uuid.uuid4().hex[:16],
            "intent": cap_id,
            "params_hash": params_hash(cap_id, params),
            "summary": _summary(cap_id, params),
            "task_id": task_id,
            "agent_id": agent_id,
            "agent_display_name": agent_display_name,
            "status": "pending",
            "created_at": now,
            "expires_at": now + ttl,
            "decided_at": None,
        }
        with self._lock:
            self._ensure_loaded()
            # Prune old terminal/expired entries.
            self._items = {
                k: v for k, v in self._items.items()
                if v.get("status") == "pending"
                and now <= v.get("expires_at", 0)
                or now - v.get("created_at", 0) < 86400}
            self._items[item["id"]] = item
            self._save_locked()
            return self._public(item, now)

    def get(self, cid: str, now: float | None = None) -> dict | None:
        now = time.time() if now is None else now
        with self._lock:
            self._ensure_loaded()
            item = self._items.get(cid)
            return self._public(item, now) if item else None

    def list_pending(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        with self._lock:
            self._ensure_loaded()
            return [self._public(i, now)
                    for i in sorted(self._items.values(),
                                    key=lambda x: x["created_at"])
                    if i["status"] == "pending"
                    and now <= i["expires_at"]]

    def decide(self, cid: str, approve: bool,
               now: float | None = None) -> dict | None:
        """Owner decision — panel bridge only, never HTTP."""
        now = time.time() if now is None else now
        with self._lock:
            self._ensure_loaded()
            item = self._items.get(cid)
            if item is None:
                return None
            if item["status"] != "pending":
                raise HTTPException(409, detail={
                    "ok": False, "code": "CONFIRMATION_DECIDED",
                    "message": f"already {item['status']}"})
            if now > item["expires_at"]:
                item["status"] = "expired"
                self._save_locked()
                raise HTTPException(409, detail={
                    "ok": False, "code": "CONFIRMATION_EXPIRED",
                    "message": "confirmation expired; agent must "
                               "request a new one"})
            item["status"] = "approved" if approve else "denied"
            item["decided_at"] = now
            self._save_locked()
            return self._public(item, now)

    def consume(self, cid: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._ensure_loaded()
            item = self._items.get(cid)
            if item is not None and item["status"] == "approved":
                item["status"] = "consumed"
                item["decided_at"] = item.get("decided_at") or now
                self._save_locked()


confirmations = ConfirmationStore()


class _ConfirmationNeeded(Exception):
    def __init__(self, reasons):
        self.reasons = reasons


# ------------------------------------------------------------ helpers
def _fresh_state() -> dict:
    from .gui import fresh_state
    return fresh_state()


def _desktop_view() -> dict:
    from .gui import fresh_state
    try:
        windows = enum_windows(include_hidden=False)
    except Exception:
        windows = []
    state = fresh_state()
    fg = state.get("foreground_window") or {}
    return {
        "foreground": {"hwnd": fg.get("hwnd"),
                       "title": sanitize_text(fg.get("title"), 80),
                       "process": fg.get("process")},
        "window_titles": sorted({sanitize_text(w.get("title"), 80)
                                 for w in windows
                                 if w.get("title")}),
        "window_count": len(windows),
    }


def structured_diff(before: dict, after: dict) -> dict:
    b = set(before.get("window_titles") or [])
    a = set(after.get("window_titles") or [])
    return {
        "foreground_before": before.get("foreground"),
        "foreground_after": after.get("foreground"),
        "foreground_changed": before.get("foreground")
        != after.get("foreground"),
        "windows_added": sorted(a - b)[:10],
        "windows_removed": sorted(b - a)[:10],
        "window_count_before": before.get("window_count"),
        "window_count_after": after.get("window_count"),
    }


def _timeout(cap: dict, params: dict) -> float:
    raw = params.get("timeout", cap["timeout_default"])
    try:
        return max(0.0, min(float(cap["timeout_max"]), float(raw)))
    except Exception:
        return float(cap["timeout_default"])


def _upgrade_error(message: str) -> HTTPException:
    return HTTPException(409, detail={
        "ok": False, "code": "INTENT_UPGRADE_REQUIRED",
        "message": message,
        "instruction": "这超出 L1 意图车道：登记任务后用通用接口"
                       "（/gui/launch、/exec 等），或换注册过的"
                       "意图能力。不要把通用点击/打字包装成小操作。"})


# ------------------------------------------------------- L1 executors
def _shortcut_dirs() -> list[Path]:
    home = Path.home()
    dirs = [home / "Desktop",
            home / "AppData/Roaming/Microsoft/Windows/Start Menu"
                   "/Programs"]
    public = Path(os.environ.get("PUBLIC", r"C:\Users\Public"))
    dirs.append(public / "Desktop")
    program_data = Path(os.environ.get("PROGRAMDATA",
                                       r"C:\ProgramData"))
    dirs.append(program_data / "Microsoft/Windows/Start Menu/Programs")
    return [d for d in dirs if d.is_dir()]


_APP_ALIASES = {
    "记事本": ["notepad.exe", "Notepad"],
    "计算器": ["calc.exe", "Calculator"],
    "画图": ["mspaint.exe", "Paint"],
    "资源管理器": ["explorer.exe"],
    "文件资源管理器": ["explorer.exe"],
}


def _app_candidates(app: str) -> list[str]:
    return _APP_ALIASES.get((app or "").strip(), [app])


def resolve_app(app: str) -> tuple[str, str]:
    """('shortcut'|'exe', target). L1 only opens installed apps by
    name — arbitrary paths/args are an exec bypass, upgrade."""
    name = (app or "").strip()
    if not name:
        raise HTTPException(400, "app/program required")
    candidates = _app_candidates(name)
    if len(candidates) > 1 or candidates[0] != name:
        last = None
        for cand in candidates:
            try:
                return resolve_app(cand)
            except HTTPException as exc:
                last = exc
        raise last
    if any(c in name for c in '"\'|&;<>`$'):
        raise _upgrade_error("app name contains shell characters")
    if "/" in name or "\\" in name:
        # A .lnk under Desktop/Start Menu is fine; anything else
        # is a path, not an app name.
        p = Path(name)
        if p.suffix.lower() == ".lnk" and p.is_file() and any(
                str(p).lower().startswith(str(d).lower())
                for d in _shortcut_dirs()):
            return "shortcut", str(p)
        raise _upgrade_error(
            "L1 opens installed apps by name, not arbitrary paths")
    # Shortcut by display name (exact stem first, then contains).
    needle = name.lower()
    exact, contains = [], []
    for base in _shortcut_dirs():
        try:
            for lnk in base.rglob("*.lnk"):
                stem = lnk.stem.lower()
                if stem == needle:
                    exact.append(lnk)
                elif needle in stem:
                    contains.append(lnk)
        except Exception:
            continue
    pool = exact or contains
    # Same shortcut often exists on Desktop AND Start Menu:
    # dedupe by stem before calling it ambiguous.
    by_stem: dict[str, Path] = {}
    for lnk in pool:
        by_stem.setdefault(lnk.stem.lower(), lnk)
    pool = list(by_stem.values())
    if len(pool) == 1:
        return "shortcut", str(pool[0])
    if len(pool) > 1:
        raise HTTPException(409, detail={
            "ok": False, "code": "APP_AMBIGUOUS",
            "message": f"{len(pool)} shortcuts match {name!r}",
            "candidates": sorted({p.stem for p in pool})[:20],
            "instruction": "用更精确的应用名重试。"})
    # App Paths registry: bare exe name only.
    exe = name if name.lower().endswith(".exe") else name + ".exe"
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER,
                     winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                        hive, r"SOFTWARE\Microsoft\Windows"
                              r"\CurrentVersion\App Paths\\" + exe) as k:
                    target, _ = winreg.QueryValueEx(k, None)
                    if target and Path(str(target).strip('"')).is_file():
                        return "exe", str(target).strip('"')
            except OSError:
                continue
    except ImportError:
        pass
    raise HTTPException(404, detail={
        "ok": False, "code": "APP_NOT_FOUND",
        "message": f"no installed app shortcut/App Paths entry "
                   f"for {name!r}",
        "instruction": "确认应用名（桌面/开始菜单里的名字），或登记"
                       "任务后用 /gui/launch 指定完整路径。"})


def _launch_target(kind: str, target: str) -> int | None:
    """Launch a resolved shortcut/exe. Store apps (WindowsApps)
    refuse direct Popen (WinError 5); ShellExecute via startfile
    is the supported path, so it is the fallback."""
    if kind == "shortcut":
        os.startfile(target)  # noqa: S606 - resolved shortcut only
        return None
    flags = 0
    for flag in ("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP",
                 "CREATE_BREAKAWAY_FROM_JOB"):
        flags |= getattr(subprocess, flag, 0)
    try:
        proc = subprocess.Popen(
            [target], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True, creationflags=flags)
        return proc.pid
    except OSError:
        os.startfile(target)  # noqa: S606 - resolved App Paths exe
        return None


def _do_open_app(params: dict, cap: dict):
    if params.get("args"):
        raise _upgrade_error("L1 open_app_and_wait takes no args")
    app = str(params.get("app") or params.get("program") or "")
    timeout = _timeout(cap, params)
    before = _desktop_view()
    kind = target = None
    pid = None
    last_exc: Exception | None = None
    for cand in _app_candidates(app):
        try:
            kind, target = resolve_app(cand)
            pid = _launch_target(kind, target)
            break
        except (HTTPException, OSError) as exc:
            last_exc = exc
            kind = target = None
            continue
    if target is None:
        if isinstance(last_exc, HTTPException):
            raise last_exc
        raise HTTPException(500, detail={
            "ok": False, "code": "APP_LAUNCH_FAILED",
            "message": f"launch failed: {last_exc}",
            "instruction": "应用解析到了但启动失败；登记任务后用 "
                           "/gui/launch 试，或确认应用可正常打开。"})
    needle = str(params.get("wait_title_contains")
                 or Path(target).stem).lower()
    proc_name = Path(target).name.lower() if kind == "exe" else ""
    t0 = time.time()
    found = None
    while time.time() - t0 < timeout:
        for win in enum_windows(include_hidden=True):
            if not win.get("visible"):
                continue
            if needle and needle in (win.get("title") or "").lower():
                found = win
                break
            if pid and win.get("pid") == pid:
                found = win
                break
            if proc_name and (win.get("process") or "").lower() \
                    == proc_name:
                found = win
                break
        if found:
            break
        time.sleep(0.3)
    after = _desktop_view()
    evidence = {
        "effect_status": "confirmed" if found else "not_confirmed",
        "condition": {"kind": "window_exists",
                      "title_contains": needle},
        "observed": found, "source": "window",
        "freshness": "just_observed",
        "diff": structured_diff(before, after),
    }
    return {"app": sanitize_text(app, 80), "resolved_kind": kind,
            "pid": pid, "found": found is not None,
            "window": found,
            "waited_ms": int((time.time() - t0) * 1000)}, evidence


def _do_focus_window(params: dict, cap: dict):
    from .gui import GuiFocus, gui_focus
    before = _desktop_view()
    result = gui_focus(GuiFocus(
        hwnd=params.get("hwnd"),
        title_contains=params.get("title_contains"),
        process=params.get("process"),
        expected_pid=params.get("expected_pid"),
        expected_process=params.get("expected_process"),
        expected_epoch=params.get("expected_epoch")))
    after = _desktop_view()
    fg = bool(result.get("foreground"))
    evidence = {
        "effect_status": "confirmed" if fg else "not_confirmed",
        "condition": {"kind": "window_foreground",
                      "hwnd": (result.get("window") or {}).get("hwnd")},
        "observed": result.get("window"), "source": "window",
        "freshness": "just_observed",
        "diff": structured_diff(before, after),
    }
    return result, evidence


def _do_wait_for(params: dict, cap: dict):
    from .waitcond import wait_for
    condition = params.get("condition") or {}
    result = wait_for(condition, _timeout(cap, params))
    met = bool(result.get("met"))
    evidence = {
        # A timeout is an honest observation, not a side effect
        # needing reconciliation (nothing was mutated).
        "effect_status": "confirmed" if met else "not_confirmed",
        "condition": condition,
        "observed": {"met": met,
                     "timed_out": bool(result.get("timed_out"))},
        "source": "wait", "freshness": "just_observed",
    }
    return result, evidence


def _do_observe(params: dict, cap: dict):
    scope = str(params.get("scope") or "snapshot").lower()
    if scope == "windows":
        try:
            windows = enum_windows(include_hidden=False)
        except Exception:
            windows = []
        data = {"windows": windows, "count": len(windows)}
    elif scope == "elements":
        win = params.get("window") or {}
        if win.get("hwnd") or win.get("title_contains") \
                or win.get("process"):
            from .uia import gui_elements
            data = gui_elements(
                hwnd=win.get("hwnd"),
                title_contains=win.get("title_contains"),
                process=win.get("process"),
                max_depth=int(params.get("max_depth", 6)),
                max_elements=int(params.get("max_elements", 300)),
                include_value=bool(params.get("include_value")),
                # Direct call: FastAPI Query defaults are objects,
                # not None — pass filters explicitly or every
                # element gets filtered out.
                name=None, automation_id=None, control_type=None)
        else:
            from .uia import foreground_elements
            data = foreground_elements(
                max_depth=int(params.get("max_depth", 6)),
                max_elements=int(params.get("max_elements", 300)),
                include_value=bool(params.get("include_value")),
                # Direct call: FastAPI Query defaults are objects,
                # not None — pass filters explicitly or every
                # element gets filtered out.
                name=None, automation_id=None, control_type=None)
    elif scope == "snapshot":
        from .gui import fresh_state
        state = fresh_state()
        try:
            windows = enum_windows(include_hidden=False)
        except Exception:
            windows = []
        data = {"foreground_window": state["foreground_window"],
                "control": state["control"],
                "windows": windows, "window_count": len(windows)}
    else:
        raise HTTPException(400, detail={
            "ok": False, "code": "UNKNOWN_SCOPE",
            "message": f"unknown observe scope {scope!r}",
            "instruction": "scope 只能是 snapshot|windows|elements。"})
    evidence = {"effect_status": "confirmed",
                "condition": {"kind": "observe", "scope": scope},
                "observed": {"scope": scope}, "source": "structured",
                "freshness": "just_observed"}
    return {"scope": scope, "data": data}, evidence


# ------------------------------------------------------- L2 executors
def _window_criteria(params: dict) -> dict:
    win = params.get("window") or {}
    if not isinstance(win, dict):
        win = {}
    return {
        "hwnd": win.get("hwnd", params.get("hwnd")),
        "title_contains": win.get("title_contains",
                                  params.get("title_contains")),
        "process": win.get("process", params.get("process")),
    }


def _walk_window(params: dict, include_value: bool = True):
    from .uia import (
        _load_uia,
        _resolve_window,
        _root_control,
        walk_elements,
    )
    auto = _load_uia()
    crit = _window_criteria(params)
    window = _resolve_window(crit["hwnd"], crit["title_contains"],
                             crit["process"])
    root = _root_control(auto, window)
    pairs, truncated = walk_elements(
        root, max_depth=10, max_elements=1500,
        include_value=include_value)
    return window, pairs, truncated


def _match_fields(pairs, fields: list[dict]):
    """Pre-resolve every field; ambiguity/missing stops BEFORE
    any write. Returns [(field, info, control)]."""
    from .uia import matches
    resolved = []
    for field in fields:
        if not isinstance(field, dict) or (
                not field.get("name")
                and not field.get("automation_id")):
            raise HTTPException(400, detail={
                "ok": False, "code": "FIELD_CRITERIA_REQUIRED",
                "message": "each field needs name or automation_id",
                "instruction": "用元素树里的可访问名或 automation_id "
                               "定位字段，不要用坐标。"})
        found = [(info, ctl) for info, ctl in pairs if matches(
            info, name=field.get("name"),
            name_contains=bool(field.get("name_contains")),
            automation_id=field.get("automation_id"),
            control_type=field.get("control_type"))]
        label = field.get("name") or field.get("automation_id")
        if not found:
            raise HTTPException(404, detail={
                "ok": False, "code": "FIELD_NOT_FOUND",
                "message": f"field not found: {label}",
                "instruction": "先 observe_readonly elements 确认"
                               "字段名再填；一个字段都没写。"})
        if len(found) > 1:
            raise HTTPException(409, detail={
                "ok": False, "code": "FIELD_AMBIGUOUS",
                "message": f"{len(found)} elements match field "
                           f"{label}; nothing was written",
                "candidates": [i for i, _ in found[:20]],
                "instruction": "加 automation_id/control_type 收窄；"
                               "歧义时停，不猜。"})
        resolved.append((field, found[0][0], found[0][1]))
    return resolved


def _set_field_value(control, info: dict, value: str) -> str:
    pattern = None
    try:
        pattern = control.GetValuePattern()
    except Exception:
        pattern = None
    if pattern is not None and not getattr(pattern, "IsReadOnly",
                                           False):
        pattern.SetValue(value)
        return "value_pattern"
    if info.get("control_type") not in ("Edit", "Document",
                                        "ComboBox", "Text"):
        raise HTTPException(422, detail={
            "ok": False, "code": "FIELD_NOT_EDITABLE",
            "message": f"element {info.get('name')!r} "
                       f"({info.get('control_type')}) has no "
                       f"writable value pattern",
            "instruction": "换可编辑字段，或登记任务走通用操作。"})
    control.SetFocus()
    time.sleep(0.15)
    win_input.press_keys(["ctrl", "a"])
    typed = win_input.type_unicode_abortable(
        value, should_abort=activity.is_locked)
    if typed < len(value):
        raise HTTPException(500, detail={
            "ok": False, "code": "FIELD_TYPE_INCOMPLETE",
            "message": f"typed {max(typed, 0)}/{len(value)} chars"})
    return "keyboard"


def _do_fill_form(params: dict, cap: dict, ctx: dict):
    fields = params.get("fields") or []
    if not isinstance(fields, list) or not fields:
        raise HTTPException(400, "fill_form needs fields[]")
    if len(fields) > 50:
        raise HTTPException(400, "fill_form fields cap is 50")
    before = _desktop_view()
    window, pairs, _trunc = _walk_window(params)
    resolved = _match_fields(pairs, fields)
    # Resolved names may escalate beyond what params showed.
    lane, reasons = classify("fill_form", params,
                             [info.get("name") for _, info, _
                              in resolved])
    if lane == "L3" and not ctx.get("confirmation_approved"):
        raise _ConfirmationNeeded(reasons)
    from .uia import element_info
    results = []
    all_verified = True
    for field, info, control in resolved:
        value = str(field.get("value") or "")
        method = _set_field_value(control, info, value)
        time.sleep(0.1)
        after_info = element_info(control, info["depth"],
                                  include_value=True)
        read_back = after_info.get("value")
        verified = read_back == value or (
            read_back is not None and value in str(read_back))
        all_verified = all_verified and verified
        results.append({
            "name": info.get("name"),
            "automation_id": info.get("automation_id"),
            "control_type": info.get("control_type"),
            "method": method,
            "value_length": len(value),
            "value_sha256": hashlib.sha256(
                value.encode("utf-8")).hexdigest(),
            "verified": verified,
        })
    after = _desktop_view()
    evidence = {
        "effect_status": "confirmed" if all_verified
        else "not_confirmed",
        "condition": {"kind": "field_values",
                      "fields": [r["name"] or r["automation_id"]
                                 for r in results]},
        "observed": {"fields": results}, "source": "uia",
        "freshness": "just_observed",
        "diff": structured_diff(before, after),
    }
    return {"window": window, "fields": results,
            "submitted": False}, evidence


def _restore_clipboard(previous, copied_text, post_copy_seq,
                       get_seq, get_text, set_text):
    """Restore only if the clipboard is still exactly what the
    copy produced. Someone else's newer copy is never clobbered."""
    if get_seq() != post_copy_seq:
        return False, "clipboard changed since copy; refusing " \
                      "to overwrite"
    if get_text() != copied_text:
        return False, "clipboard content changed since copy; " \
                      "refusing to overwrite"
    if set_text(previous) is False:
        return False, "clipboard restore failed"
    return True, ""


def _do_copy_reply(params: dict, cap: dict, ctx: dict):
    previous = clipboard.get_text()
    if previous is None and clipboard.format_count() > 0:
        raise HTTPException(409, detail={
            "ok": False, "code": "CLIPBOARD_NON_TEXT",
            "message": "clipboard holds non-text content that "
                       "cannot be restored",
            "instruction": "剪贴板里是非文本内容，复制会覆盖且无法"
                           "恢复；等主人处理或明确同意后再试。"})
    window, pairs, _trunc = _walk_window(params,
                                         include_value=False)
    from .uia import matches
    crit = params.get("button") or {}
    if not isinstance(crit, dict):
        crit = {}
    if crit.get("name") or crit.get("automation_id"):
        found = [(i, c) for i, c in pairs if matches(
            i, name=crit.get("name"),
            name_contains=bool(crit.get("name_contains", True)),
            automation_id=crit.get("automation_id"),
            control_type=crit.get("control_type"))]
    else:
        found = []
        for needle in ("复制", "copy"):
            found = [(i, c) for i, c in pairs
                     if needle in (i.get("name") or "").lower()
                     and i.get("control_type") in
                     ("Button", "MenuItem", "Hyperlink", "Text", "")]
            if found:
                break
    if not found:
        raise HTTPException(404, detail={
            "ok": False, "code": "COPY_BUTTON_NOT_FOUND",
            "message": "no copy button matched",
            "instruction": "先 observe elements 找到复制按钮的"
                           "名字/automation_id 再传 button 定位；"
                           "不要选中全文复制。"})
    if len(found) > 1:
        raise HTTPException(409, detail={
            "ok": False, "code": "COPY_BUTTON_AMBIGUOUS",
            "message": f"{len(found)} copy buttons match; "
                       f"scroll so only the target reply's button "
                       f"is present, or narrow button criteria",
            "candidates": [i for i, _ in found[:20]],
            "instruction": "歧义时停：划到目标回复底部让复制按钮"
                           "唯一，或用 automation_id 收窄。"})
    info, control = found[0]
    lane, reasons = classify("copy_reply", params, [info.get("name")])
    if lane == "L3" and not ctx.get("confirmation_approved"):
        raise _ConfirmationNeeded(reasons)
    before = _desktop_view()
    if params.get("scroll_to_bottom"):
        win_input.press_keys(["end"])
        time.sleep(0.3)
    seq_before = clipboard.sequence_number()
    from .uia import _try_patterns
    method = _try_patterns(control, (
        "GetInvokePattern", "GetSelectionItemPattern",
        "GetTogglePattern", "GetLegacyIAccessiblePattern"))
    if method is None:
        rect = info.get("rect") or {}
        if not rect.get("width") or not rect.get("height"):
            raise HTTPException(422, "copy button not invokable "
                                     "and has no rectangle")
        win_input.click(rect["x"] + rect["width"] // 2,
                        rect["y"] + rect["height"] // 2)
        method = "coordinate"
    timeout = _timeout(cap, params)
    t0 = time.time()
    seq_after = seq_before
    while time.time() - t0 < timeout:
        seq_after = clipboard.sequence_number()
        if seq_after != seq_before:
            break
        time.sleep(0.1)
    copied = clipboard.get_text() if seq_after != seq_before else None
    restored, restore_note = False, ""
    if seq_after != seq_before and params.get("restore", True):
        # Also when the copy produced no readable text (non-text
        # formats, empty): the owner's previous clipboard was
        # already overwritten, so put it back if it is still
        # exactly what this copy left behind.
        restored, restore_note = _restore_clipboard(
            previous, copied, seq_after,
            clipboard.sequence_number, clipboard.get_text,
            clipboard.set_text)
    after = _desktop_view()
    confirmed = bool(copied)
    evidence = {
        "effect_status": "confirmed" if confirmed
        else "not_confirmed",
        "condition": {"kind": "clipboard_sequence_changed"},
        "observed": {"chars": len(copied or ""),
                     "restored": restored,
                     "restore_note": restore_note},
        "source": "clipboard", "freshness": "just_observed",
        "diff": structured_diff(before, after),
    }
    virtual_stored = False
    if copied and ctx.get("agent_id"):
        try:
            from .vclipboard import store as _vc
            _vc.set(ctx["agent_id"], copied)
            virtual_stored = True
        except Exception:
            virtual_stored = False
    return {"window": window, "button": info, "method": method,
            "text": copied, "chars": len(copied or ""),
            "clipboard_restored": restored,
            "virtual_clipboard_stored": virtual_stored,
            "restore_note": restore_note}, evidence


def _do_activate(params: dict, cap: dict, ctx: dict):
    from .uia import ElementAction, _find_element, _try_patterns
    crit = params.get("element") or {}
    if not isinstance(crit, dict):
        crit = {}
    win = _window_criteria(params)
    req = ElementAction(
        hwnd=win["hwnd"], title_contains=win["title_contains"],
        process=win["process"],
        expected_pid=params.get("expected_pid"),
        expected_process=params.get("expected_process"),
        name=crit.get("name"),
        name_contains=bool(crit.get("name_contains")),
        automation_id=crit.get("automation_id"),
        control_type=crit.get("control_type"),
        expected_epoch=params.get("expected_epoch"))
    window, info, control = _find_element(req)
    lane, reasons = classify("activate_element", params,
                             [info.get("name")])
    if lane == "L3" and not ctx.get("confirmation_approved"):
        raise _ConfirmationNeeded(reasons)
    before = _desktop_view()
    method = _try_patterns(control, (
        "GetInvokePattern", "GetSelectionItemPattern",
        "GetTogglePattern", "GetLegacyIAccessiblePattern"))
    if method is None:
        rect = info.get("rect") or {}
        if not rect.get("width") or not rect.get("height"):
            raise HTTPException(422, "element not invokable and "
                                     "has no rectangle")
        win_input.click(rect["x"] + rect["width"] // 2,
                        rect["y"] + rect["height"] // 2)
        method = "coordinate"
    after = _desktop_view()
    if params.get("verify"):
        from .verify import verify as run_verify
        evidence = run_verify(params["verify"],
                              float(params.get("verify_timeout", 5)))
        evidence["diff"] = structured_diff(before, after)
    else:
        evidence = {"effect_status": "not_requested",
                    "diff": structured_diff(before, after)}
    return {"window": window, "element": info,
            "method": method}, evidence


def _execute(cap_id: str, params: dict, cap: dict, ctx: dict):
    if cap_id == "open_app_and_wait":
        return _do_open_app(params, cap)
    if cap_id == "focus_window":
        return _do_focus_window(params, cap)
    if cap_id == "wait_for":
        return _do_wait_for(params, cap)
    if cap_id == "observe_readonly":
        return _do_observe(params, cap)
    if cap_id == "fill_form":
        return _do_fill_form(params, cap, ctx)
    if cap_id == "copy_reply":
        return _do_copy_reply(params, cap, ctx)
    if cap_id == "activate_element":
        return _do_activate(params, cap, ctx)
    raise HTTPException(400, f"unknown intent {cap_id!r}")


# ------------------------------------------------------------- routes
class IntentRequest(BaseModel):
    intent: str
    params: dict = Field(default_factory=dict)
    confirmation_id: str | None = None
    request_id: str | None = None
    # Optional intent statement for the bubble (display only).
    intent_text: str = ""


class ConfirmationCreate(BaseModel):
    intent: str
    params: dict = Field(default_factory=dict)
    ttl_seconds: float = 180


def _task_id(request: Request) -> str | None:
    return request.headers.get("x-fastmesh-task") or \
        request.query_params.get("task_id")


_instance_ctx: contextvars.ContextVar = contextvars.ContextVar(
    "fastmesh_intent_instance", default="")


_intent_text_ctx: contextvars.ContextVar = contextvars.ContextVar(
    "fastmesh_intent_text", default="")


def _op_meta(cap_id, lane, implicit):
    return {"capability": cap_id, "lane": lane,
            "implicit": implicit}


def _record(task_id, cap_id, lane, outcome, started, evidence=None,
            implicit=False, request_id=None, recon=True,
            summary_suffix="", agent_id=None, params=None):
    """One-shot rejected/failed record (begin+finish)."""
    ex = protocol_store.record_execution(
        task_id, kind="intent",
        summary=f"intent {cap_id} [{lane}] -> {outcome}"
                f"{summary_suffix}",
        outcome=outcome, started_at=started, method="POST",
        path="/intent",
        request_id=request_id, evidence=evidence,
        operation=_op_meta(cap_id, lane, implicit),
        recon=recon, agent_id=agent_id,
        instance_id=_instance_ctx.get(),
        intent=_intent_text_ctx.get(),
        fingerprint=params_hash(cap_id, params or {}),
        target=_summary(cap_id, params or {}))
    return ex["id"], ex


def _begin(task_id, cap_id, lane, started, implicit, request_id,
           agent_id, params):
    """Operation persisted BEFORE the intent executes."""
    return protocol_store.begin_operation(
        task_id, kind="intent",
        summary=f"intent {cap_id} [{lane}]",
        method="POST", path="/intent", agent_id=agent_id,
        instance_id=_instance_ctx.get(),
        intent=_intent_text_ctx.get(),
        request_id=request_id,
        fingerprint=params_hash(cap_id, params or {}),
        started_at=started,
        operation=_op_meta(cap_id, lane, implicit),
        target=_summary(cap_id, params or {}),
        title=f"意图 · {cap_id}")


def _finish(op, cap_id, lane, outcome, evidence=None,
            recon=True, summary_suffix=""):
    ex = protocol_store.finish_operation(
        op["id"], outcome=outcome, evidence=evidence,
        summary=f"intent {cap_id} [{lane}] -> {outcome}"
                f"{summary_suffix}",
        recon=recon,
        operation={**_op_meta(cap_id, lane,
                              not op.get("task_id")),
                   "id": op["id"]})
    return ex["id"], ex


def _confirmation_gate(cap_id: str, params: dict,
                       confirmation_id: str | None,
                       reasons: list[str],
                       identity=None, task_id=None,
                       store=None) -> dict:
    """Validate an L3 confirmation; returns its public record.
    Raises 409 with a machine-readable code on every refusal."""
    how = ("先 POST /intent/confirmations {intent, params} 建确认"
           "请求，主人在面板「时间线」批准后，带 confirmation_id "
           "和完全相同的 params 重试。参数变了必须重新确认。")
    if not confirmation_id:
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_REQUIRED",
            "message": "high-risk intent needs owner confirmation",
            "reasons": reasons, "instruction": how})
    item = (store or confirmations).get(confirmation_id)
    if item is None:
        raise HTTPException(404, detail={
            "ok": False, "code": "CONFIRMATION_NOT_FOUND",
            "message": "confirmation not found", "instruction": how})
    if identity is not None and item.get("agent_id") and \
            item["agent_id"] != identity.agent_id:
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_AGENT_MISMATCH",
            "message": "confirmation was approved for another agent",
            "instruction": "L3 批准只绑定申请的 Agent+任务+参数，"
                           "不能借用别的 Agent 的批准；自己重新"
                           "建确认请求。"})
    if item.get("task_id") and item["task_id"] != task_id:
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_TASK_MISMATCH",
            "message": "confirmation bound to another task",
            "instruction": "L3 批准绑定申请时的任务；换任务要重新"
                           "建确认请求。"})
    if item["intent"] != cap_id or \
            item["params_hash"] != params_hash(cap_id, params):
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_PARAMS_CHANGED",
            "message": "params differ from the confirmed request; "
                       "confirmation is bound to exact params",
            "instruction": how})
    if item["status"] == "expired":
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_EXPIRED",
            "message": "confirmation expired", "instruction": how})
    if item["status"] == "denied":
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_DENIED",
            "message": "owner denied this confirmation",
            "instruction": "主人已拒绝，不要换参数绕过；停下来汇报。"})
    if item["status"] == "consumed":
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_CONSUMED",
            "message": "confirmation already used (single-use)",
            "instruction": how})
    if item["status"] != "approved":
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_PENDING",
            "message": "waiting for owner approval in the panel",
            "confirmation": item,
            "instruction": "等主人在面板时间线批准，不要循环重试；"
                           "可 GET /intent/confirmations/{id} 查状态。"})
    return item


@router.get("/intent/capabilities", dependencies=AUTH)
def list_capabilities():
    """Capability registry (ships with the service version)."""
    return {"ok": True, "registry_version": __version__,
            "capabilities": [
                {"id": cid, **cap}
                for cid, cap in CAPABILITIES.items()]}


@router.post("/intent/confirmations", dependencies=AUTH)
def create_confirmation(req: ConfirmationCreate,
                        request: Request):
    """Request owner confirmation for an L3 intent. Approval
    happens only in the local panel — no HTTP approve route."""
    if req.intent not in CAPABILITIES:
        raise HTTPException(400, detail={
            "ok": False, "code": "UNKNOWN_INTENT",
            "message": f"unknown intent {req.intent!r}",
            "capabilities": sorted(CAPABILITIES)})
    identity = identity_from_request(request)
    if identity is not None and not identity.has("l3_request"):
        raise HTTPException(403, detail={
            "ok": False,
            "code": "READONLY_AGENT" if identity.readonly
                    else "CAPABILITY_DENIED",
            "message": "agent cannot request L3",
            "capability": "l3_request",
            "do_not_retry": True,
            "instruction": "你的详细设置里没有勾选「请求 L3 确认」，"
                           "不能请求 L3。需要请主人在面板勾选。"})
    task_id = _task_id(request)
    # Task optional (0.10.38); an explicit wrong id is rejected,
    # never downgraded to a taskless confirmation.
    protocol_store.validate_task_for_write(task_id, identity)
    lane, reasons = classify(req.intent, req.params)
    item = confirmations.create(
        req.intent, req.params, task_id=task_id,
        ttl_seconds=req.ttl_seconds,
        agent_id=identity.agent_id if identity else None,
        agent_display_name=identity.display_name if identity else "")
    return {"ok": True, "confirmation": item, "lane": lane,
            "reasons": reasons,
            "instruction": "等主人在面板「时间线」批准/拒绝；"
                           "批准后带 confirmation_id + 完全相同"
                           "params 调 POST /intent。"}


@router.get("/intent/confirmations/{confirmation_id}",
            dependencies=AUTH)
def get_confirmation(confirmation_id: str):
    item = confirmations.get(confirmation_id)
    if item is None:
        raise HTTPException(404, "confirmation not found")
    return {"ok": True, "confirmation": item}


@router.post("/intent", dependencies=AUTH)
def run_intent(req: IntentRequest, request: Request):
    """Run one semantic intent in its server-classified lane.
    No Task required in any lane (0.10.38); the Operation is
    persisted before execution. L3 still needs owner panel
    approval bound to exact params."""
    started = time.time()
    cap_id = req.intent
    params = req.params or {}
    task_id = _task_id(request)
    identity = identity_from_request(request)
    agent_id = identity.agent_id if identity else None
    from .protocol import _instance_id as _inst_of
    _instance_ctx.set(_inst_of(request))
    _intent_text_ctx.set(sanitize_text(
        req.intent_text or intent_from_headers(
            {k.lower(): v for k, v in request.headers.items()}),
        200))
    if cap_id not in CAPABILITIES:
        _record(None, cap_id, "denied", "rejected", started,
                implicit=True, request_id=req.request_id,
                recon=False, summary_suffix=" (unknown intent)",
                agent_id=agent_id, params=params)
        raise HTTPException(400, detail={
            "ok": False, "code": "UNKNOWN_INTENT",
            "message": f"unknown intent {cap_id!r}; unknown "
                       f"intents are denied by default",
            "capabilities": sorted(CAPABILITIES),
            "instruction": "用注册过的意图能力，或走通用接口。"
                           "通用 click/type 永远不是 L1。"})
    cap = CAPABILITIES[cap_id]
    lane, reasons = classify(cap_id, params)
    # Optional task: explicit wrong id rejected, never downgraded.
    try:
        task = protocol_store.validate_task_for_write(
            task_id, identity)
    except HTTPException as exc:
        _record(None, cap_id, lane, "rejected", started,
                implicit=True, request_id=req.request_id,
                recon=False, summary_suffix=" (invalid task_id)",
                agent_id=agent_id, params=params)
        raise exc
    task_id = task["id"] if task else None
    valid_task = task is not None
    # Identity-card capabilities, authoritative.
    needed = [f"intent_{lane.lower()}"] if lane in ("L1", "L2") \
        else ["l3_request", "intent_l2"]
    if cap["mutating"]:
        needed.append("desktop_gui")
    if cap_id == "copy_reply":
        needed.append("clipboard")
    missing = [c for c in needed
               if identity is not None and not identity.has(c)]
    if missing:
        _record(None, cap_id, lane, "rejected", started,
                implicit=True, request_id=req.request_id,
                recon=False,
                summary_suffix=f" (capability {missing[0]} denied)",
                agent_id=agent_id, params=params)
        raise HTTPException(403, detail={
            "ok": False,
            "code": "READONLY_AGENT" if identity.readonly
                    else "CAPABILITY_DENIED",
            "message": f"capability not granted: {missing[0]}",
            "capability": missing[0],
            "do_not_retry": True,
            "instruction": "你的详细设置里没有勾选这项能力（"
                           f"{missing[0]}），已在执行前拒绝。"
                           "需要请主人在面板 Agent 页勾选。"})
    # Pending-reconciliation replay block (this operation only).
    if cap["mutating"] and agent_id:
        pending = protocol_store.pending_replay(
            agent_id, req.request_id,
            params_hash(cap_id, params))
        if pending is not None:
            _record(None, cap_id, lane, "rejected", started,
                    implicit=True, request_id=req.request_id,
                    recon=False,
                    summary_suffix=" (replay blocked)",
                    agent_id=agent_id, params=params)
            raise HTTPException(409, detail={
                "ok": False, "code": "RECONCILIATION_REQUIRED",
                "message": "identical intent pending "
                           "reconciliation; replay blocked",
                "operation_id": pending["id"],
                "pending_operation_id": pending["id"],
                "do_not_retry": True,
                "instruction": "上一次相同意图结果未确认，先核对"
                    "真实状态，再 POST /protocol/operations/"
                    f"{pending['id']}/reconcile "
                    "{action: confirm|void}；其他操作不受影响。"})
    ctx = {"task_id": task_id, "confirmation_approved": False,
           "agent_id": agent_id}
    confirmation = None
    if req.confirmation_id or lane == "L3":
        try:
            confirmation = _confirmation_gate(
                cap_id, params, req.confirmation_id, reasons,
                identity=identity, task_id=task_id)
        except HTTPException as exc:
            _record(task_id, cap_id, lane, "rejected", started,
                    implicit=not valid_task,
                    request_id=req.request_id, recon=False,
                    summary_suffix=" (confirmation gate)",
                    agent_id=agent_id, params=params)
            raise exc
        ctx["confirmation_approved"] = True
    implicit = not valid_task
    # Operation first: persist before execution; failure = no run.
    try:
        op = _begin(task_id, cap_id, lane, started, implicit,
                    req.request_id, agent_id, params)
    except Exception as exc:
        raise HTTPException(500, detail={
            "ok": False, "code": "OPERATION_RECORD_FAILED",
            "message": "could not persist operation record; "
                       "intent not executed"}) from exc
    try:
        if cap["mutating"]:
            if activity.is_locked():
                raise user_takeover_error()
            fake_req = SimpleNamespace(
                headers={"x-fastmesh-task": task_id or "",
                         "x-fastmesh-instance-id":
                             _instance_ctx.get()},
                state=SimpleNamespace(fastmesh_identity=identity))
            with contextlib.contextmanager(gui_serial)(fake_req):
                if activity.is_locked():
                    raise user_takeover_error()
                activity.check_epoch(params.get("expected_epoch"))
                result, evidence = _execute(cap_id, params, cap, ctx)
        else:
            result, evidence = _execute(cap_id, params, cap, ctx)
    except _ConfirmationNeeded as needed_exc:
        _finish(op, cap_id, "L3", "rejected", recon=False,
                summary_suffix=" (escalated, confirmation needed)")
        raise HTTPException(409, detail={
            "ok": False, "code": "CONFIRMATION_REQUIRED",
            "message": "resolved context escalates to L3",
            "reasons": needed_exc.reasons,
            "instruction": "先 POST /intent/confirmations "
                           "{intent, params}，主人在面板批准后带 "
                           "confirmation_id + 相同 params 重试。"}) from None
    except HTTPException as exc:
        outcome = "rejected" if exc.status_code in (
            400, 403, 404, 409, 413, 422, 423, 429) else "failed"
        _finish(op, cap_id, lane, outcome, recon=False,
                summary_suffix=f" ({exc.status_code})")
        raise
    except Exception as exc:
        _finish(op, cap_id, lane, "failed", recon=False)
        raise HTTPException(500, detail={
            "ok": False, "code": "INTENT_FAILED",
            "message": str(exc)[:300]}) from exc
    if confirmation is not None:
        confirmations.consume(confirmation["id"])
    if not evidence or evidence.get("effect_status") in (
            None, "not_requested"):
        evidence = {"effect_status": "insufficient",
                    "template": cap.get("verify_contract", ""),
                    "source": "intent-capability"}
    operation_id, ex = _finish(
        op, cap_id, lane, "done", evidence=evidence,
        recon=bool(cap["mutating"]))
    return {
        "ok": True, "intent": cap_id, "lane": lane,
        "capability_version": cap["version"],
        "operation": {"id": operation_id, "capability": cap_id,
                      "lane": lane, "implicit": implicit,
                      "session_id": ex.get("session_id"),
                      "verification_category":
                          ex.get("verification_category")},
        "operation_id": operation_id,
        "result": result, "evidence": evidence,
        "agent": identity.public() if identity else None,
        "protocol_task_id": ex.get("task_id"),
        "execution_id": ex["id"],
        # Slim by default (0.10.39); ?detail=1 or
        # X-FastMesh-Detail: full returns all dimensions.
        "result_dimensions": (ex["result"]
                              if wants_detail(request)
                              else slim_result(ex)),
        "state": _fresh_state(),
    }

"""Operation protocol: Operation / Task / Evidence timeline (0.10.38).

Ceremony reduction (design doc section 15): every controlled write
auto-creates a first-class Operation record BEFORE execution; a
Task is optional (delegation / long / owner-visible goals only)
and is never auto-created. Strict admission is identity +
identity-card capability based; 428 no longer means "missing task
registration". An explicitly supplied wrong task_id is rejected
(404 nonexistent / 403 another agent's / 409 terminal or offered),
never silently downgraded to a taskless operation. Unknown
outcomes enter needs_reconciliation at the Operation layer and
block replay of that operation only.

P1: subtask tree (parent_task_id + delegation metadata:
claimed_actor_id is agent self-report, auth_principal is the
server-confirmed bound-device agent — never conflated), parent
completion blocked by open children, trusted server-derived
stats (no agent self-reported metrics, no scoring).

Foundation layer below MCP/skills. HTTP stays stateless — no
Session, no heartbeat, no fake "connected". What the PC can prove
is recorded: a Task the owner asked for, Executions the host ran,
Evidence observed afterwards. Agent self-reported activity is a
timestamped hint only; the authoritative display never claims
"thinking" or "stuck".

Routes live under /protocol/* because /tasks/{id} already belongs
to exec jobs. Write operations accept an OPTIONAL
``X-FastMesh-Task: <id>`` header (or ``task_id`` in JSON
body/query) plus an optional ``X-FastMesh-Intent`` statement for
the bubble (absent = no penalty). Read-only calls, protocol task
management and local hook event ingestion are exempt
from operation recording. There is no emergency bypass: identity
and capability checks apply to every bound agent.

Results are separate dimensions, never one ambiguous done:
transport, execution (a nonzero exec exit is failed even on HTTP
200), verification (operation-level evidence; goal success is a
separate dimension only an explicit task completion asserts),
task (or "none" when taskless), operation. Verification category
is one of success / failed / unknown /
success_insufficient_verification / rejected: a click that was
sent but has no semantic postcondition is the insufficient
category, NOT a claimed confirmation and NOT reconciliation.
Unconfirmed/violated/unknown outcomes enter
needs_reconciliation on the Operation; a linked task cannot
complete until resolved, but other operations proceed.

Persistence: one JSON file in the data dir (same pattern as
gui-ops.json). Metadata is durable; summaries are sanitized and
capped; raw screenshots/clipboard/prompts are never stored.
Restart honesty: executions left ``running`` become ``unknown``,
non-terminal tasks become ``stale``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .agents import (
    HISTORY_ID,
    agent_store,
    capability_for_route,
    gui_lease,
    presence_store,
)
from .core import logger, settings
from .security import identity_from_headers, require_auth

TASK_STATUSES = ("registered", "offered", "active", "waiting_user", "stale",
                 "needs_reconciliation",
                 "completed", "cancelled", "failed")
TERMINAL = ("completed", "cancelled", "failed")
EFFECT_STATUSES = ("confirmed", "not_confirmed", "violated",
                   "unknown", "not_requested")
MAX_TASKS = 300
MAX_EXECUTIONS_PER_TASK = 500
MAX_OPERATIONS = 2000
# Session auto-grouping + intent carry window (display only,
# never a Task, no authorization/lifecycle semantics).
SESSION_IDLE_SECONDS = 1800.0
# Historical (pre-multi-agent) tasks have no living owner agent:
# nobody can close them over HTTP (403 TASK_NOT_OWNED for every
# bound agent). Past this idle age the system archives them
# itself; the owner panel can close any task sooner.
HISTORICAL_TASK_ARCHIVE_SECONDS = 3600.0
VERIFICATION_CATEGORIES = ("success", "failed", "unknown",
                           "success_insufficient_verification",
                           "rejected")


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).isoformat()


def sanitize_text(text: object, cap: int = 200) -> str:
    """Single-line printable summary; never raw prompts/clipboard."""
    out = " ".join(str(text or "").split())
    out = "".join(ch for ch in out if ch.isprintable())
    return out[:cap]


def _needs_recon(ex: dict) -> bool:
    effect = (ex.get("evidence") or {}).get("effect_status")
    return effect in ("not_confirmed", "violated", "unknown") or \
        ex.get("outcome") in ("unknown", "interrupted")


def _recon_reason(ex: dict) -> str:
    effect = (ex.get("evidence") or {}).get("effect_status")
    if effect in ("not_confirmed", "violated", "unknown"):
        return f"verification {effect}"
    return f"execution {ex.get('outcome')}"


def verification_category(outcome: str, evidence: dict | None) -> str:
    """Operation-success four-state (+rejected), split from goal
    success. Unknown effect -> reconciliation; insufficient
    verification is its own honest category."""
    effect = (evidence or {}).get("effect_status")
    if outcome == "rejected":
        return "rejected"
    if outcome in ("unknown", "interrupted") or effect in (
            "not_confirmed", "violated", "unknown"):
        return "unknown"
    if outcome in ("failed",):
        return "failed"
    if outcome in ("done", "detached", "running"):
        if effect == "confirmed":
            return "success"
        return "success_insufficient_verification"
    return "unknown"


def slim_result(ex: dict) -> dict:
    """Default write-response result (0.10.39): the four
    dimensions collapse to what steers the next step. Full
    dimensions + evidence stay in the Operation record
    (GET /protocol/operations/{id}) and return inline with
    ?detail=1 or header X-FastMesh-Detail: full."""
    return {
        "status": ex.get("status") or ex.get("outcome"),
        "verification_category": ex.get("verification_category"),
        "needs_reconciliation": (
            (ex.get("reconciliation") or {}).get("state")
            == "needed"),
        "operation_id": ex.get("id"),
    }


def wants_detail(scope_or_request) -> bool:
    """?detail=1 or X-FastMesh-Detail: full (ASGI scope or
    FastAPI Request)."""
    try:
        headers = scope_or_request.headers
        if str(headers.get("x-fastmesh-detail", "")).lower() \
                in ("full", "1", "true"):
            return True
        params = scope_or_request.query_params
        return str(params.get("detail", "")).lower() in (
            "1", "true", "full")
    except AttributeError:
        pass
    scope = scope_or_request or {}
    hdrs = {k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])}
    if hdrs.get("x-fastmesh-detail", "").lower() in (
            "full", "1", "true"):
        return True
    return _query_param(scope, "detail") in ("1", "true", "full")


def timeline_summary_row(row: dict) -> dict:
    """One slim timeline row (0.10.39): who/what/status/
    verification, needs_reconciliation prominent, timestamps,
    task + intent only when present. Full evidence by
    operation id."""
    out = {
        "id": row.get("id"),
        "agent_id": row.get("agent_id")
        or row.get("owner_agent_id"),
        "display_name": row.get("owner_display_name"),
        "kind": row.get("kind"),
        "title": row.get("title"),
        "status": row.get("status") or row.get("outcome"),
        "verification_category":
            row.get("verification_category"),
        "started_at": int(row["started_at"])
        if row.get("started_at") else None,
    }
    # Prominent when true; absent means false (keeps 20-row
    # payload near 4KB).
    if (row.get("reconciliation") or {}).get("state") == "needed":
        out["needs_reconciliation"] = True
    if row.get("duration_ms"):
        out["duration_ms"] = row["duration_ms"]
    if row.get("task_id"):
        out["task_id"] = row["task_id"]
        if row.get("task_title"):
            out["task_title"] = row["task_title"]
    if row.get("target"):
        out["target"] = row["target"]
    if row.get("intent"):
        out["intent"] = row["intent"]
    if row.get("is_subagent"):
        out["is_subagent"] = True
        out["actor_label"] = row.get("actor_label") or "子代理操作中"
    return out


def session_summary_row(row: dict) -> dict:
    """Session summary without operation_ids (display grouping
    only; ids via ?detail=1 or operations?session_id=)."""
    keys = ("session_id", "is_task", "label", "agent_id",
            "display_name", "operation_count",
            "last_activity_at", "intent",
            "pending_reconciliation")
    return {k: row.get(k) for k in keys
            if k == "is_task" or row.get(k) not in (None, "")}


def stats_summary(stats: dict, per_agent: bool = True) -> dict:
    """Slim stats: totals (+ compact per-agent counts).
    per_task and instance lists are detail=1 only."""
    out = {"source": stats.get("source"),
           "totals": stats.get("totals")}
    if per_agent:
        keys = ("agent_id", "display_name", "executions",
                "failed", "unconfirmed",
                "pending_reconciliation", "screenshots",
                "open_tasks")
        out["per_agent"] = [
            {k: row.get(k) for k in keys}
            for row in stats.get("per_agent", [])]
    return out


_OP_TITLES = [
    ("/exec/stream", "执行命令（流式）"), ("/exec", "执行命令"),
    ("/files/text-write", "写入文本文件"),
    ("/files/upload-raw", "上传文件"),
    ("/files/upload-archive", "上传并解压"),
    ("/files/upload-session", "分片上传"),
    ("/gui/click", "点击"), ("/gui/type", "输入文字"),
    ("/gui/key", "按键"), ("/gui/move", "移动鼠标"),
    ("/gui/scroll", "滚动"), ("/gui/drag", "拖拽"),
    ("/gui/focus", "聚焦窗口"), ("/gui/launch", "启动程序"),
    ("/gui/sequence", "桌面输入序列"),
    ("/gui/window-close", "关闭窗口"),
    ("/gui/window-action", "窗口操作"),
    ("/gui/element/click", "点击元素"),
    ("/gui/element/focus", "聚焦元素"),
    ("/clipboard/virtual/paste", "粘贴虚拟剪贴板"),
    ("/clipboard/virtual", "虚拟剪贴板"),
    ("/gui/clipboard", "写剪贴板"),
    ("/gui/request-resume", "申请恢复操作"),
    ("/system/process-kill", "结束进程"),
    ("/events/adapters", "切换事件适配器"),
    ("/screenshot", "截图"), ("/intent", "意图操作"),
]


def operation_title(kind: str, path: str = "",
                    summary: str = "") -> str:
    for prefix, title in _OP_TITLES:
        if path.startswith(prefix):
            return title
    if summary and "intent " in summary:
        return "意图操作"
    return {"gui": "桌面操作", "exec": "执行命令",
            "file": "文件操作", "process": "进程操作",
            "config": "配置操作", "intent": "意图操作",
            "screenshot": "截图"}.get(kind, "操作")


_TARGET_SECRET_RES = [
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_\-\.]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)\b(token|secret|password|passwd|api[_-]?key|"
               r"credential|authorization)\b(\s*[:=]\s*|\s+)\S+"),
    re.compile(r"(://[^/\s:@]+:)[^@\s/]+(@)"),
    re.compile(r"\b[A-Za-z0-9_\-+/=]{40,}\b"),
]


def redact_target_text(text: object, cap: int = 180) -> str:
    """Human target line for panel/timeline: what was acted on,
    secret-looking spans masked, single line, capped."""
    out = sanitize_text(text, 600)
    for pattern in _TARGET_SECRET_RES:
        out = pattern.sub(
            lambda m: (m.group(1) + "[已打码]" + m.group(2))
            if m.lastindex and m.lastindex >= 2
            and m.group(1).endswith(":")
            else "[已打码]", out)
    return out[:cap] + ("…" if len(out) > cap else "")


def operation_target(path: str, body: dict | None,
                     query: dict | None = None) -> str:
    """Safe 'what/where' for an operation record (0.11.0).

    Whitelist per route: command line, file path, app/window/
    element name, recipient. Typed text and clipboard content are
    never stored — only their length. Without this the panel can
    only say 执行命令 and the owner cannot tell what to verify."""
    b = body if isinstance(body, dict) else {}
    q = query or {}

    def pick(*keys):
        for key in keys:
            value = b.get(key)
            if value in (None, ""):
                value = q.get(key)
            if value not in (None, ""):
                return value
        return None

    def text_len(*keys):
        value = pick(*keys)
        return len(str(value)) if value is not None else None

    if path in ("/exec", "/exec/stream"):
        cmd = pick("command", "cmd", "script")
        if isinstance(cmd, list):
            cmd = " ".join(str(c) for c in cmd)
        return redact_target_text(cmd) if cmd else ""
    if path.startswith("/files/"):
        target = pick("path", "dest", "destination", "target",
                      "file_path", "filename", "name")
        return redact_target_text(target) if target else ""
    if path in ("/gui/type", "/gui/clipboard",
                "/clipboard/virtual", "/clipboard/virtual/paste"):
        n = text_len("text", "content", "value")
        where = pick("window_title", "title", "app")
        base = f"{n} 个字" if n is not None else ""
        return redact_target_text(
            " · ".join(x for x in (base, str(where or "")) if x))
    if path == "/gui/key":
        keys = pick("keys", "key", "hotkey")
        if isinstance(keys, list):
            keys = "+".join(str(k) for k in keys)
        return redact_target_text(keys) if keys else ""
    if path == "/gui/sequence":
        steps = b.get("steps") if isinstance(
            b.get("steps"), list) else []
        actions = [str(s.get("action") or s.get("type") or "")
                   for s in steps if isinstance(s, dict)]
        actions = [a for a in actions if a]
        return redact_target_text(
            f"{len(steps)} 步" + (
                "：" + "、".join(actions[:6]) if actions else ""))
    if path == "/intent":
        cap = pick("capability", "cap_id", "intent", "action")
        params = b.get("params") if isinstance(
            b.get("params"), dict) else {}
        detail = params.get("app") or params.get("title") \
            or params.get("window_title") or params.get("path") \
            or params.get("url") or params.get("name")
        return redact_target_text(
            " · ".join(str(x) for x in (cap, detail) if x))
    if path.startswith("/mailbox"):
        to = pick("to_agent_id", "to")
        return redact_target_text(f"发给 {to}") if to else ""
    generic = pick("app", "program", "window_title", "title",
                   "element_name", "name", "text_label", "label",
                   "path", "url", "process_name", "pid", "hwnd",
                   "adapter_id", "to_agent_id")
    if generic is not None:
        return redact_target_text(generic)
    x, y = pick("x"), pick("y")
    if x is not None and y is not None:
        return f"坐标 ({x}, {y})"
    return ""


def _claimed_mismatch(claimed: str, owner_agent_id: str,
                      store=None) -> bool:
    claimed = sanitize_text(claimed, 80)
    if not claimed or claimed == owner_agent_id:
        return False
    for agent in (store or agent_store).list_agents():
        if agent["agent_id"] != owner_agent_id and claimed in (
                agent["agent_id"], agent["display_name"]):
            return True
    return False


def task_owner(task: dict | None) -> str:
    if not task:
        return HISTORY_ID
    owner = task.get("owner_agent_id") or task.get("auth_principal")
    # Pre-multi-agent tasks have no recorded owner agent.
    return HISTORY_ID if owner in (None, "", "token-holder") else owner


def task_not_owned_error(task: dict, identity,
                         store=None) -> HTTPException:
    owner = task_owner(task)
    return HTTPException(403, detail={
        "ok": False, "code": "TASK_NOT_OWNED",
        "message": "task belongs to another agent",
        "owner_agent_id": owner,
        "owner_display_name": (store or agent_store)
            .display_name(owner),
        "task_id": task.get("id"), "task_title": task.get("title"),
        "do_not_retry": True,
        "instruction": "这个任务属于别的 Agent，你只能读不能推进。"
                       "登记自己的任务，或请主人处理；不要重试"
                       "写这个任务。"})


def _pending_recon(task: dict) -> list[dict]:
    return [ex for ex in task.get("executions", [])
            if (ex.get("reconciliation") or {}).get("state")
            == "needed"]


class ProtocolStore:
    def __init__(self, data_dir=None, stale_seconds: float | None = None,
                 restart_honesty: bool = True):
        self._dir = data_dir
        self.agent_store = agent_store
        self._lock = threading.RLock()
        self._tasks: dict[str, dict] = {}
        self._operations: dict[str, dict] = {}
        # Panel/read-only stores pass False: merely viewing the
        # timeline must not stale tasks or unknown-ify operations
        # that the service process is still running.
        self._restart_honesty = restart_honesty
        self._loaded = False
        self._mtime = None
        self.stale_seconds = stale_seconds if stale_seconds is not None \
            else float(os.environ.get("FASTMESH1211_TASK_STALE_SECONDS",
                                      "120"))

    @property
    def _path(self):
        base = self._dir if self._dir is not None else settings.data_dir
        return base / "protocol.json"

    # ---------------------------------------------------------- persist
    def _ensure_loaded(self) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except Exception:
            mtime = None
        if self._loaded and mtime == self._mtime:
            return
        self._loaded = True
        self._mtime = mtime
        self._tasks = {}
        self._operations = {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        tasks = raw.get("tasks")
        operations = raw.get("operations")
        changed = False
        if isinstance(operations, dict):
            for oid, op in operations.items():
                if not isinstance(op, dict):
                    continue
                if self._restart_honesty and \
                        op.get("status") == "running" and \
                        op.get("outcome") == "running":
                    # Service died mid-operation: unknown, needs
                    # reconciliation at the Operation layer.
                    op["status"] = op["outcome"] = "unknown"
                    op["finished_at"] = op.get("finished_at") or _now()
                    op["verification_category"] = "unknown"
                    changed = True
                if _needs_recon(op) and not op.get("reconciliation"):
                    op["reconciliation"] = {
                        "state": "needed",
                        "reason": _recon_reason(op)}
                    changed = True
                self._operations[oid] = op
        if not isinstance(tasks, dict):
            if changed:
                self._save_locked()
            return
        for tid, task in tasks.items():
            if not isinstance(task, dict):
                continue
            for ex in task.get("executions", []):
                if self._restart_honesty and \
                        ex.get("outcome") == "running":
                    ex["outcome"] = "unknown"
                    ex["finished_at"] = ex.get("finished_at") or _now()
                    changed = True
                if _needs_recon(ex) and not ex.get("reconciliation"):
                    ex["reconciliation"] = {
                        "state": "needed",
                        "reason": _recon_reason(ex)}
                    changed = True
            if self._restart_honesty and \
                    task.get("status") not in TERMINAL \
                    and task.get("status") != "offered":
                if _pending_recon(task):
                    task["status"] = "needs_reconciliation"
                else:
                    # Restarted: cannot prove the agent is still
                    # on it. Stale only — never auto-completed.
                    task["status"] = "stale"
                changed = True
            self._tasks[tid] = task
        for task in list(self._tasks.values()):
            if self._archive_stale_historical_locked(task):
                changed = True
        if changed:
            self._save_locked()

    def _save_locked(self, strict: bool = False) -> None:
        """Persist tasks+operations. strict=True (operation begin)
        raises on failure: recording must not degrade into
        execute-first-record-later."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(
                {"tasks": self._tasks,
                 "operations": self._operations},
                ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._path)
            try:
                self._mtime = self._path.stat().st_mtime
            except Exception:
                pass
        except Exception:
            if strict:
                raise
            logger.exception("protocol: failed to persist")

    def _prune_locked(self) -> None:
        if len(self._tasks) > MAX_TASKS:
            ordered = sorted(self._tasks.values(),
                             key=lambda t: t.get("updated_at") or 0)
            for task in ordered:
                if len(self._tasks) <= MAX_TASKS:
                    break
                if task.get("status") in TERMINAL or \
                        task.get("temporary"):
                    self._tasks.pop(task["id"], None)
        if len(self._operations) > MAX_OPERATIONS:
            ordered = sorted(
                self._operations.values(),
                key=lambda o: o.get("started_at") or 0)
            for op in ordered:
                if len(self._operations) <= MAX_OPERATIONS:
                    break
                # Never prune running or pending-reconciliation
                # operations: they still block replay/completion.
                if op.get("status") == "running":
                    continue
                if (op.get("reconciliation") or {}).get(
                        "state") == "needed":
                    continue
                self._operations.pop(op["id"], None)

    # ---------------------------------------------------------- tasks
    def create_task(self, title: str, *, temporary: bool = False,
                    parent_task_id: str | None = None,
                    claimed_actor_id: str = "",
                    delegation_note: str = "",
                    owner_agent_id: str = HISTORY_ID,
                    owner_display_name: str = "",
                    assignee_agent_id: str | None = None,
                    delegated_from_agent_id: str | None = None,
                    needs_gui: bool = False,
                    requires_gui: bool = False,
                    instance_id: str = "") -> dict:
        now = _now()
        with self._lock:
            self._ensure_loaded()
            parent = None
            if parent_task_id:
                parent = self._tasks.get(parent_task_id)
                if parent is None or parent.get("temporary"):
                    raise HTTPException(400, detail={
                        "ok": False, "code": "PARENT_TASK_INVALID",
                        "message": "parent_task_id not found",
                        "instruction": "父任务不存在或已清理：先登记"
                            "父任务，再以 parent_task_id 建子任务。"})
                if parent.get("status") in TERMINAL:
                    raise HTTPException(409, detail={
                        "ok": False, "code": "PARENT_TASK_TERMINAL",
                        "message": "parent task already finished",
                        "instruction": "父任务已收尾，不能再挂子任务；"
                            "重新登记一个任务。"})
        task = {
            "id": uuid.uuid4().hex[:16],
            "title": sanitize_text(title, 120) or "未命名任务",
            # Cross-agent delegation (0.10.35): child starts
            # "offered" to the assignee; only accept makes it
            # writable, decline cancels it. Owner = assignee so
            # executions/evidence carry the real actor.
            "status": "offered" if assignee_agent_id else "registered",
            "assignee_agent_id": assignee_agent_id,
            "delegated_from_agent_id": delegated_from_agent_id,
            "delegation_state": ("offered" if assignee_agent_id
                                 else None),
            "delegation_needs_gui": bool(needs_gui),
            # Intent declaration only (0.10.37): shown in panel/
            # bubble so others know desktop work is coming. It
            # reserves nothing; first GUI write acquires lease.
            "requires_gui": bool(requires_gui or needs_gui),
            "instance_id": sanitize_text(instance_id, 64),
            "temporary": temporary,
            "parent_task_id": parent_task_id,
            "claimed_actor_id": sanitize_text(claimed_actor_id, 80),
            # Server-confirmed principal: the bound-device agent
            # that created the task.
            # claimed_actor_id is self-report traceability only;
            # a mismatch is flagged, never trusted.
            "auth_principal": owner_agent_id,
            "owner_agent_id": owner_agent_id,
            "owner_display_name": owner_display_name
            or agent_store.display_name(owner_agent_id),
            # Flag only impersonation-shaped claims: naming a
            # DIFFERENT registered agent. Sub-agent labels under
            # the same identity are normal delegation traceability.
            "claimed_mismatch": _claimed_mismatch(
                claimed_actor_id, owner_agent_id,
                store=self.agent_store),
            "delegation_note": sanitize_text(delegation_note),
            "depth": (int(parent.get("depth") or 0) + 1)
                     if parent else 0,
            "created_at": now, "updated_at": now,
            "last_activity_at": now,
            "executions": [],
        }
        with self._lock:
            self._ensure_loaded()
            self._tasks[task["id"]] = task
            self._prune_locked()
            self._save_locked()
            return self._public(task)

    def get_task(self, task_id: str) -> dict | None:
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None:
                return None
            self._refresh_stale_locked(task)
            return self._public(task, full=True)

    def list_tasks(self, limit: int = 50) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            tasks = sorted(self._tasks.values(),
                           key=lambda t: t.get("updated_at") or 0,
                           reverse=True)
            out = []
            for task in tasks[:max(1, min(200, limit))]:
                self._refresh_stale_locked(task)
                out.append(self._public(task))
            return out

    def valid_task(self, task_id: str | None) -> bool:
        """Admission: a real registered, non-terminal task."""
        if not task_id:
            return False
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            return bool(task and not task.get("temporary")
                        and task.get("status") not in TERMINAL
                        and task.get("status") != "offered")

    def validate_task_for_write(self, task_id: str | None,
                                identity) -> dict | None:
        """Optional-task admission (0.10.38). No task_id = taskless
        operation, allowed. An explicit task_id is NEVER downgraded:
        nonexistent 404, another agent's 403, terminal/offered 409.
        Returns the raw task or None."""
        if not task_id:
            return None
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None or task.get("temporary"):
                raise HTTPException(404, detail={
                    "ok": False, "code": "TASK_NOT_FOUND",
                    "message": "task_id does not exist",
                    "task_id": task_id, "do_not_retry": True,
                    "instruction": "带错了 task_id，服务端不会把它"
                        "降级成无任务操作。去掉 task_id 直接做"
                        "（服务端自动记 Operation），或先显式"
                        "登记任务再带正确的 id。"})
            if identity is not None and \
                    task_owner(task) != identity.agent_id:
                raise task_not_owned_error(task, identity,
                                           store=self.agent_store)
            if task.get("status") == "offered":
                raise HTTPException(409, detail={
                    "ok": False, "code": "DELEGATION_NOT_ACCEPTED",
                    "message": "offered delegation not accepted yet",
                    "task_id": task_id, "do_not_retry": True,
                    "instruction": "先接受委派再推进这个子任务；"
                        "不要绕过接受直接写。"})
            if task.get("status") in TERMINAL:
                raise HTTPException(409, detail={
                    "ok": False, "code": "TASK_TERMINAL",
                    "message": "task already finished",
                    "task_id": task_id,
                    "task_status": task.get("status"),
                    "do_not_retry": True,
                    "instruction": "任务已收尾，不能再挂操作。"
                        "去掉 task_id 直接做，或登记新任务。"})
            return task

    def task_owner_id(self, task_id: str | None) -> str | None:
        if not task_id:
            return None
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            return task_owner(task) if task else None

    def owned_task(self, task_id: str | None, identity) -> dict | None:
        """Raw task if it exists; raises TASK_NOT_OWNED when the
        caller is not its owner (identity None = panel/owner path,
        unaffected)."""
        if not task_id:
            return None
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if identity is not None and \
                    task_owner(task) != identity.agent_id:
                raise task_not_owned_error(task, identity,
                                           store=self.agent_store)
            return task

    def ancestor_agents(self, task_id: str) -> list[str]:
        """Owners/delegators up the parent chain (cycle guard for
        cross-agent delegation)."""
        with self._lock:
            self._ensure_loaded()
            out, seen, cur = [], set(), task_id
            while cur and cur not in seen:
                seen.add(cur)
                task = self._tasks.get(cur)
                if task is None:
                    break
                for agent_id in (task_owner(task),
                                 task.get("delegated_from_agent_id")):
                    if agent_id and agent_id not in out:
                        out.append(agent_id)
                cur = task.get("parent_task_id")
            return out

    def accept_delegation(self, task_id: str, identity) -> dict:
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None:
                raise HTTPException(404, "task not found")
            if task_owner(task) != identity.agent_id:
                raise task_not_owned_error(task, identity)
            if task.get("status") != "offered":
                raise HTTPException(409, detail={
                    "ok": False, "code": "DELEGATION_NOT_OFFERED",
                    "message": "task is not awaiting acceptance",
                    "do_not_retry": True})
            task["status"] = "registered"
            task["delegation_state"] = "accepted"
            task["updated_at"] = task["last_activity_at"] = _now()
            self._save_locked()
            return self._public(task, full=True)

    def decline_delegation(self, task_id: str, identity,
                           reason: str = "") -> dict:
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None:
                raise HTTPException(404, "task not found")
            if task_owner(task) != identity.agent_id:
                raise task_not_owned_error(task, identity)
            if task.get("status") != "offered":
                raise HTTPException(409, detail={
                    "ok": False, "code": "DELEGATION_NOT_OFFERED",
                    "message": "task is not awaiting acceptance",
                    "do_not_retry": True})
            task["status"] = "cancelled"
            task["delegation_state"] = "declined"
            task["decline_reason"] = sanitize_text(reason)
            task["updated_at"] = task["last_activity_at"] = _now()
            self._save_locked()
            return self._public(task, full=True)

    def reconcile_operation(self, operation_id: str, action: str,
                            note: str = "",
                            identity=None) -> dict | None:
        """Confirm/void one pending operation (taskless or linked).
        Also resolves old task executions by id. Owner agent
        only when identity is given (panel passes None)."""
        if action not in ("confirm", "void"):
            raise HTTPException(400, "action must be confirm or void")
        with self._lock:
            self._ensure_loaded()
            op = self._operations.get(operation_id)
            if op is not None:
                if identity is not None and \
                        op.get("agent_id") != identity.agent_id:
                    raise HTTPException(403, detail={
                        "ok": False, "code": "OPERATION_NOT_OWNED",
                        "message": "operation belongs to another agent",
                        "operation_id": operation_id,
                        "do_not_retry": True})
                op["reconciliation"] = {
                    "state": "confirmed" if action == "confirm"
                             else "voided",
                    "reason": (op.get("reconciliation") or {})
                              .get("reason", ""),
                    "note": sanitize_text(note),
                    "resolved_at": _now(),
                }
                self._sync_task_execution_locked(op)
                self._save_locked()
                return self._public_operation(op)
            # Legacy execution nested in a task (pre-0.10.38 data).
            for task in self._tasks.values():
                target = next(
                    (ex for ex in task.get("executions", [])
                     if ex.get("id") == operation_id), None)
                if target is None:
                    continue
                if identity is not None and \
                        task_owner(task) != identity.agent_id:
                    raise task_not_owned_error(
                        task, identity, store=self.agent_store)
                target["reconciliation"] = {
                    "state": "confirmed" if action == "confirm"
                             else "voided",
                    "reason": (target.get("reconciliation") or {})
                              .get("reason", ""),
                    "note": sanitize_text(note),
                    "resolved_at": _now(),
                }
                if not _pending_recon(task) and task.get(
                        "status") == "needs_reconciliation":
                    task["status"] = "active"
                task["updated_at"] = task["last_activity_at"] = _now()
                self._save_locked()
                return {**target, "task_id": task["id"],
                        "operation_id": target["id"]}
            return None

    def update_task(self, task_id: str, *, status: str | None = None,
                    title: str | None = None) -> dict | None:
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None:
                return None
            now = _now()
            if task.get("status") == "offered" and status not in (
                    None, "cancelled"):
                raise HTTPException(409, detail={
                    "ok": False, "code": "DELEGATION_NOT_ACCEPTED",
                    "message": "offered delegation must be accepted "
                               "or declined first",
                    "do_not_retry": True,
                    "instruction": "先 POST /mailbox/delegations/"
                        f"{task_id}/accept 接受，或 /decline 拒绝，"
                        "再推进这个子任务。"})
            if status == "completed":
                open_children = [t for t in self._tasks.values()
                                 if t.get("parent_task_id") == task_id
                                 and t.get("status") not in TERMINAL]
                if open_children:
                    raise HTTPException(409, detail={
                        "ok": False, "code": "CHILD_TASKS_OPEN",
                        "message": "child tasks still open",
                        "open_child_task_ids": [
                            t["id"] for t in open_children],
                        "instruction": "子任务未收尾（或有待核对）："
                            "等子任务完成/取消并核对完，父任务才能"
                            "完成。不要替子任务假装完成。"})
            if status is not None:
                if status not in TASK_STATUSES:
                    raise HTTPException(
                        400, f"status must be one of {TASK_STATUSES}")
                pending_ids = [ex["id"]
                               for ex in _pending_recon(task)]
                pending_ids += [
                    op["id"] for op in self._operations.values()
                    if op.get("task_id") == task_id
                    and (op.get("reconciliation") or {}).get(
                        "state") == "needed"
                    and op["id"] not in pending_ids]
                if status == "completed" and pending_ids:
                    raise HTTPException(409, detail={
                        "ok": False,
                        "code": "RECONCILIATION_REQUIRED",
                        "message": "task has operations needing "
                                   "reconciliation",
                        "pending_execution_ids": pending_ids,
                        "pending_operation_ids": pending_ids,
                        "instruction": "先核对每条待确认执行：POST "
                            "/protocol/operations/{id}/reconcile "
                            "{execution_id, action: confirm|void}，"
                            "再完成任务。不要盲目重试原操作。"})
                task["status"] = status
            if title:
                task["title"] = sanitize_text(title, 120)
            task["updated_at"] = now
            task["last_activity_at"] = now
            self._save_locked()
            # GUI lease binds actor+instance, not Task (0.10.38):
            # finishing a task does not release the lease; idle
            # timeout / explicit release / takeover do.
            return self._public(task, full=True)

    def _task_pending_ids_locked(self, task: dict) -> list[str]:
        ids = [ex["id"] for ex in _pending_recon(task)]
        ids += [op["id"] for op in self._operations.values()
                if op.get("task_id") == task.get("id")
                and (op.get("reconciliation") or {}).get(
                    "state") == "needed"
                and op["id"] not in ids]
        return ids

    def _open_children_locked(self, task_id: str) -> list[dict]:
        return [t for t in self._tasks.values()
                if t.get("parent_task_id") == task_id
                and t.get("status") not in TERMINAL]

    def _archive_stale_historical_locked(
            self, task: dict, now: float | None = None) -> bool:
        """System cleanup: a historical-identity task idle past
        the archive threshold is closed as cancelled. Never
        touches a living agent's task, and never hides pending
        reconciliation or open children. Caller saves."""
        if task.get("status") in TERMINAL or task.get("temporary"):
            return False
        if task_owner(task) != HISTORY_ID:
            return False
        now = _now() if now is None else now
        last = (task.get("last_activity_at")
                or task.get("updated_at")
                or task.get("created_at") or now)
        if now - last <= HISTORICAL_TASK_ARCHIVE_SECONDS:
            return False
        if self._task_pending_ids_locked(task):
            return False
        if self._open_children_locked(task.get("id") or ""):
            return False
        task["status"] = "cancelled"
        task["archived_at"] = now
        task["archive_reason"] = "stale_historical"
        task["closed_by"] = "system"
        return True

    def owner_close_task(self, task_id: str) -> dict | None:
        """Owner panel close (local bridge only, no HTTP route):
        the human owner may close any agent's task, including
        historical ones no agent owns. Pending reconciliation
        must be resolved first, never silently buried."""
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if task.get("status") in TERMINAL:
                return self._public(task, full=True)
            pending = self._task_pending_ids_locked(task)
            if pending:
                raise HTTPException(409, detail={
                    "ok": False,
                    "code": "RECONCILIATION_REQUIRED",
                    "message": "task has operations needing "
                               "reconciliation",
                    "pending_operation_ids": pending,
                    "instruction": "先核对完待确认操作，再关闭"
                                   "这个任务。"})
            children = self._open_children_locked(task_id)
            if children:
                raise HTTPException(409, detail={
                    "ok": False, "code": "CHILD_TASKS_OPEN",
                    "message": "child tasks still open",
                    "open_child_task_ids": [
                        t["id"] for t in children],
                    "instruction": "子任务还没收尾，先关子任务。"})
            now = _now()
            task["status"] = "cancelled"
            task["archived_at"] = now
            task["archive_reason"] = "owner_closed"
            task["closed_by"] = "owner"
            self._save_locked()
            return self._public(task, full=True)

    def _refresh_stale_locked(self, task: dict) -> None:
        if self._archive_stale_historical_locked(task):
            self._save_locked()
            return
        if task.get("status") in TERMINAL or task.get("temporary"):
            return
        if task.get("status") in ("stale", "needs_reconciliation",
                                  "offered"):
            return
        if _now() - (task.get("last_activity_at") or 0) \
                > self.stale_seconds:
            task["status"] = "stale"
            self._save_locked()

    # ------------------------------------------------------ operations
    def _session_for_locked(self, agent_id: str,
                            instance_id: str, now: float) -> str:
        """Display-only auto-grouping: same agent+instance with
        <30min idle gap shares a session_id. Never a Task."""
        latest = None
        for op in self._operations.values():
            if op.get("agent_id") == agent_id and \
                    (op.get("instance_id") or "") == \
                    (instance_id or ""):
                if latest is None or (op.get("started_at") or 0) > \
                        (latest.get("started_at") or 0):
                    latest = op
        if latest is not None and now - \
                (latest.get("finished_at")
                 or latest.get("started_at") or 0) \
                <= SESSION_IDLE_SECONDS and \
                latest.get("session_id"):
            return latest["session_id"]
        return uuid.uuid4().hex[:16]

    def begin_operation(self, task_id: str | None, *, kind: str,
                        summary: str, method: str = "",
                        path: str = "", agent_id: str | None = None,
                        instance_id: str = "", intent: str = "",
                        request_id: str | None = None,
                        fingerprint: str = "",
                        started_at: float | None = None,
                        operation: dict | None = None,
                        title: str = "", target: str = "") -> dict:
        """Create+persist the Operation BEFORE execution. Raises
        on persistence failure — caller must not execute."""
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id) if task_id else None
            now = started_at or _now()
            agent = agent_id or (task_owner(task) if task
                                 else HISTORY_ID)
            op = {
                "id": uuid.uuid4().hex[:16],
                "operation_id": None,  # filled below (== id)
                "task_id": task["id"] if task else None,
                "kind": sanitize_text(kind, 40),
                "title": sanitize_text(
                    title or operation_title(kind, path, summary),
                    80),
                "summary": sanitize_text(summary),
                "target": redact_target_text(target) if target else "",
                "method": sanitize_text(method, 10),
                "path": sanitize_text(path, 200),
                "status": "running", "outcome": "running",
                "started_at": now, "finished_at": None,
                "duration_ms": None,
                "request_id": request_id,
                "fingerprint": fingerprint or "",
                "retries": 0,
                "evidence": {"effect_status": "not_requested"},
                "verification_category":
                    "success_insufficient_verification",
                "goal_status": "not_assessed",
                "agent_id": agent,
                "instance_id": sanitize_text(instance_id, 64),
                "intent": sanitize_text(intent, 200),
                "session_id": self._session_for_locked(
                    agent, sanitize_text(instance_id, 64), now),
                "would_reject": False,
                "rejected_unregistered": False,
            }
            op["operation_id"] = op["id"]
            if operation is not None:
                op["operation"] = operation
            self._operations[op["id"]] = op
            self._prune_locked()
            try:
                self._save_locked(strict=True)
            except Exception:
                self._operations.pop(op["id"], None)
                raise
            return dict(op)

    def finish_operation(self, operation_id: str, *,
                         outcome: str = "done",
                         evidence: dict | None = None,
                         transport: str = "ok",
                         finished_at: float | None = None,
                         summary: str | None = None,
                         request_id: str | None = None,
                         recon: bool = True,
                         would_reject: bool = False,
                         rejected_unregistered: bool = False,
                         operation: dict | None = None) -> dict:
        with self._lock:
            self._ensure_loaded()
            op = self._operations.get(operation_id)
            if op is None:
                raise KeyError(operation_id)
            now = finished_at or _now()
            op["outcome"] = outcome
            op["status"] = outcome
            op["finished_at"] = now
            op["duration_ms"] = int(max(
                0.0, now - (op.get("started_at") or now)) * 1000)
            if summary:
                op["summary"] = sanitize_text(summary)
            if request_id:
                op["request_id"] = request_id
            if operation is not None:
                op["operation"] = operation
            op["would_reject"] = bool(would_reject)
            op["rejected_unregistered"] = bool(rejected_unregistered)
            ev = evidence or {"effect_status": "not_requested"}
            # Split operation vs goal verification in evidence too.
            ev = {**ev, "scope": ev.get("scope", "operation"),
                  "goal_status": "not_assessed"}
            op["evidence"] = ev
            op["verification_category"] = verification_category(
                outcome, ev)
            if recon and _needs_recon(op):
                op["reconciliation"] = {
                    "state": "needed", "reason": _recon_reason(op)}
            elif (op.get("reconciliation") or {}).get(
                    "state") == "needed" and not _needs_recon(op):
                op.pop("reconciliation", None)
            self._sync_task_execution_locked(op)
            task = self._tasks.get(op.get("task_id") or "")
            op["result"] = {
                "transport": transport,
                "execution": outcome,
                "verification": ev.get("effect_status",
                                       "not_requested"),
                "verification_category":
                    op["verification_category"],
                "goal": "not_assessed",
                "task": task["status"] if task else "none",
                "operation": op["status"],
            }
            # Re-sync so the task copy carries result too.
            self._sync_task_execution_locked(op, touch=False)
            self._prune_locked()
            self._save_locked()
            return {**op, "task_title":
                    task["title"] if task else ""}

    def _sync_task_execution_locked(self, op: dict,
                                    touch: bool = True) -> None:
        """Mirror the operation into its explicit task (same id)
        so task views/completion blocking keep working. Taskless
        operations touch no task — none is auto-created."""
        task = self._tasks.get(op.get("task_id") or "")
        if task is None:
            return
        entry = {k: op.get(k) for k in (
            "id", "operation_id", "task_id", "kind", "title",
            "summary", "target", "method", "path", "status", "outcome",
            "started_at", "finished_at", "duration_ms",
            "request_id", "retries", "evidence",
            "verification_category", "goal_status", "agent_id",
            "instance_id", "intent", "session_id", "would_reject",
            "rejected_unregistered", "reconciliation", "result",
            "operation") if op.get(k) is not None}
        executions = task.setdefault("executions", [])
        for i, ex in enumerate(executions):
            if ex.get("id") == op["id"]:
                executions[i] = entry
                break
        else:
            executions.append(entry)
        del executions[:-MAX_EXECUTIONS_PER_TASK]
        if not touch:
            return
        now = _now()
        task["updated_at"] = now
        task["last_activity_at"] = now
        if _pending_recon(task) and task["status"] not in (
                "cancelled", "failed"):
            task["status"] = "needs_reconciliation"
        elif task["status"] in ("registered", "stale"):
            task["status"] = "active"
        elif task["status"] == "needs_reconciliation" and \
                not _pending_recon(task):
            task["status"] = "active"

    def discard_operation(self, operation_id: str) -> None:
        """Remove a just-begun operation (idempotent dedupe: the
        replay was not a new execution)."""
        with self._lock:
            self._ensure_loaded()
            self._operations.pop(operation_id, None)
            self._save_locked()

    def find_operation_by_request(self, agent_id: str,
                                  request_id: str | None
                                  ) -> dict | None:
        if not request_id:
            return None
        with self._lock:
            self._ensure_loaded()
            for op in sorted(self._operations.values(),
                             key=lambda o: o.get("started_at")
                             or 0, reverse=True):
                if op.get("agent_id") == agent_id and \
                        op.get("request_id") == request_id:
                    return self._public_operation(op)
            return None

    def pending_replay(self, agent_id: str,
                       request_id: str | None,
                       fingerprint: str = "",
                       dedupe_route: bool = False) -> dict | None:
        """A pending-reconciliation operation blocks replay of
        ITSELF (identical fingerprint, same agent) — never the
        agent's other work. On idempotency-dedupe routes, a replay
        carrying the SAME request_id is exempt: the handler
        returns the original outcome without re-executing, which
        is the safe path, not a blind replay."""
        with self._lock:
            self._ensure_loaded()
            for op in self._operations.values():
                if op.get("agent_id") != agent_id:
                    continue
                if (op.get("reconciliation") or {}).get(
                        "state") != "needed":
                    continue
                if request_id and \
                        op.get("request_id") == request_id:
                    if dedupe_route:
                        continue
                    return self._public_operation(op)
                if fingerprint and \
                        op.get("fingerprint") == fingerprint:
                    if dedupe_route and request_id and \
                            op.get("request_id") == request_id:
                        continue
                    return self._public_operation(op)
            return None

    def record_execution(self, task_id: str | None, *, kind: str,
                         summary: str, outcome: str = "done",
                         started_at: float | None = None,
                         finished_at: float | None = None,
                         request_id: str | None = None,
                         retries: int = 0,
                         evidence: dict | None = None,
                         transport: str = "ok",
                         would_reject: bool = False,
                         rejected_unregistered: bool = False,
                         operation: dict | None = None,
                         recon: bool = True,
                         agent_id: str | None = None,
                         instance_id: str = "",
                         intent: str = "", method: str = "",
                         path: str = "", target: str = "",
                         fingerprint: str = "") -> dict:
        """Compat one-shot record = begin+finish Operation. No
        temp task is auto-created (0.10.38)."""
        op = self.begin_operation(
            task_id, kind=kind, summary=summary, method=method,
            path=path, agent_id=agent_id, instance_id=instance_id,
            intent=intent, request_id=request_id,
            fingerprint=fingerprint, started_at=started_at,
            operation=operation, target=target)
        return self.finish_operation(
            op["id"], outcome=outcome, evidence=evidence,
            transport=transport, finished_at=finished_at,
            recon=recon, would_reject=would_reject,
            rejected_unregistered=rejected_unregistered)

    def _public_operation(self, op: dict) -> dict:
        out = dict(op)
        out["operation_id"] = op["id"]
        out["owner_agent_id"] = op.get("agent_id")
        out["owner_display_name"] = self.agent_store.display_name(
            op.get("agent_id") or HISTORY_ID)
        task = self._tasks.get(op.get("task_id") or "")
        out["task_title"] = task["title"] if task else ""
        out["started_at_iso"] = _iso(op.get("started_at"))
        out["finished_at_iso"] = _iso(op.get("finished_at"))
        out["age_seconds"] = round(max(
            0.0, _now() - (op.get("finished_at")
                           or op.get("started_at") or _now())), 1)
        return out

    def list_operations(self, limit: int = 100,
                        agent_id: str | None = None,
                        status: str | None = None,
                        session_id: str | None = None) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            ops = sorted(self._operations.values(),
                         key=lambda o: o.get("started_at") or 0,
                         reverse=True)
            out = []
            for op in ops:
                if agent_id and op.get("agent_id") != agent_id:
                    continue
                if status and op.get("status") != status:
                    continue
                if session_id and \
                        op.get("session_id") != session_id:
                    continue
                out.append(self._public_operation(op))
                if len(out) >= max(1, min(500, limit)):
                    break
            return out

    def pending_reconciliation(self) -> list[dict]:
        """Every operation waiting on owner/agent verification,
        newest first — no recent-N window, old ones must not
        hide behind newer records."""
        with self._lock:
            self._ensure_loaded()
            ops = [o for o in self._operations.values()
                   if (o.get("reconciliation") or {}).get("state")
                   == "needed"]
            ops.sort(key=lambda o: o.get("started_at") or 0,
                     reverse=True)
            return [self._public_operation(o) for o in ops]

    def delete_operations_before(self, cutoff: float) -> dict:
        """Owner-panel cleanup: drop timeline records older than
        cutoff. Running and pending-reconciliation operations are
        never deleted (they still block replay/completion);
        they are counted as skipped so the panel can say so."""
        with self._lock:
            self._ensure_loaded()
            deleted = skipped = 0
            for oid, op in list(self._operations.items()):
                ts = op.get("finished_at") or op.get("started_at") \
                    or 0
                if ts >= cutoff:
                    continue
                if op.get("status") == "running" or (
                        op.get("reconciliation") or {}).get(
                        "state") == "needed":
                    skipped += 1
                    continue
                del self._operations[oid]
                deleted += 1
            for task in self._tasks.values():
                executions = task.get("executions") or []
                kept = []
                for ex in executions:
                    ts = ex.get("finished_at") or \
                        ex.get("started_at") or 0
                    if ts < cutoff and ex.get("outcome") != \
                            "running" and (
                            ex.get("reconciliation") or {}).get(
                            "state") != "needed":
                        if ex.get("id") not in self._operations:
                            deleted += 1
                        continue
                    kept.append(ex)
                task["executions"] = kept
            if deleted:
                self._save_locked()
            return {"deleted": deleted, "skipped": skipped}

    def delete_operations(self, operation_ids=None,
                          clear_all: bool = False) -> dict:
        """Owner-panel cleanup by selection (or clear all).
        Running and pending-reconciliation records are kept and
        counted as skipped, same rule as delete_operations_before."""
        wanted = None if clear_all else {
            str(i) for i in (operation_ids or [])}
        with self._lock:
            self._ensure_loaded()
            deleted = skipped = 0
            deleted_ids = set()
            for oid, op in list(self._operations.items()):
                if wanted is not None and oid not in wanted:
                    continue
                if op.get("status") == "running" or (
                        op.get("reconciliation") or {}).get(
                        "state") == "needed":
                    skipped += 1
                    continue
                del self._operations[oid]
                deleted_ids.add(oid)
                deleted += 1
            for task in self._tasks.values():
                executions = task.get("executions") or []
                kept = []
                for ex in executions:
                    eid = ex.get("id")
                    if wanted is not None and eid not in wanted:
                        kept.append(ex)
                        continue
                    if ex.get("outcome") == "running" or (
                            ex.get("reconciliation") or {}).get(
                            "state") == "needed":
                        kept.append(ex)
                        continue
                    if eid not in deleted_ids:
                        deleted += 1  # orphan execution, no op row
                    continue
                task["executions"] = kept
            if deleted:
                self._save_locked()
            return {"deleted": deleted, "skipped": skipped}

    def get_operation(self, operation_id: str) -> dict | None:
        with self._lock:
            self._ensure_loaded()
            op = self._operations.get(operation_id)
            return self._public_operation(op) if op else None

    @staticmethod
    def actor_fields(task: dict | None) -> dict:
        """Subagent label (0.10.48): a child task (parent_task_id)
        or a self-reported claimed_actor_id means a subagent is
        operating, not the main agent. Plain label for bubble,
        panel and timeline; display only, never authorization."""
        sub = bool(task and (task.get("parent_task_id")
                             or task.get("claimed_actor_id")))
        return {"is_subagent": sub,
                "actor_label": "子代理操作中" if sub else ""}

    def derived_activity(self, agent_id: str | None = None
                         ) -> dict | None:
        """Provable activity from executions only: running /
        recent / waiting-reconciliation / stale / failed. Never
        "thinking". Optional intent is carried per agent+instance
        for the session window; absent intent is fine."""
        with self._lock:
            self._ensure_loaded()
            ops = [o for o in self._operations.values()
                   if agent_id is None
                   or o.get("agent_id") == agent_id]
            if not ops:
                return None
            op = max(ops, key=lambda o: o.get("started_at") or 0)
            now = _now()
            age = max(0.0, now - (op.get("finished_at")
                                  or op.get("started_at") or now))
            pending = [o for o in ops
                       if (o.get("reconciliation") or {}).get(
                           "state") == "needed"]
            if pending and op.get("id") not in [
                    o["id"] for o in pending]:
                # Waiting-reconciliation outranks a newer success
                # only in the count; phrase stays about latest.
                pass
            if op.get("status") == "running":
                stale = now - (op.get("started_at") or now) > \
                    self.stale_seconds
                phrase = "状态陈旧" if stale else "正在执行"
                state = "stale" if stale else "running"
            elif (op.get("reconciliation") or {}).get(
                    "state") == "needed":
                phrase, state = "等待核对", "needs_reconciliation"
            elif op.get("status") == "failed":
                phrase, state = "最近操作失败", "failed"
            elif op.get("status") == "rejected":
                phrase, state = "最近操作被拒", "rejected"
            elif age > SESSION_IDLE_SECONDS:
                phrase, state = "状态陈旧", "stale"
            else:
                phrase, state = "最近执行", "recent"
            if state == "stale" and age > 3600 and not pending:
                return None  # old history, not current activity
            intent = op.get("intent") or ""
            if not intent:
                for other in sorted(
                        ops, key=lambda o: o.get("started_at")
                        or 0, reverse=True):
                    if other.get("instance_id") == \
                            op.get("instance_id") and \
                            other.get("intent") and now - \
                            (other.get("started_at") or 0) \
                            <= SESSION_IDLE_SECONDS:
                        intent = other["intent"]
                        break
            task = self._tasks.get(op.get("task_id") or "")
            return {
                "agent_id": op.get("agent_id"),
                "display_name": self.agent_store.display_name(
                    op.get("agent_id") or HISTORY_ID),
                "operation_id": op["id"],
                "title": op.get("title") or "操作",
                "intent": intent,
                "state": state, "phrase": phrase,
                "status": op.get("status"),
                "verification_category":
                    op.get("verification_category"),
                "age_seconds": round(age, 1),
                "session_id": op.get("session_id"),
                "instance_id": op.get("instance_id", ""),
                "task_id": op.get("task_id"),
                "task_title": task["title"] if task else "",
                "requires_gui": bool(task and
                                     task.get("requires_gui")),
                "pending_reconciliation": len(pending),
                **self.actor_fields(task),
                "claimed_actor_id":
                    task.get("claimed_actor_id", "") if task else "",
                "parent_task_id":
                    task.get("parent_task_id") if task else None,
                "source": "derived-from-operations",
            }

    def bubble_candidates(self) -> list[dict]:
        """Bubble candidates: body who·task, top border-break runtime,
        bottom border-break operation, status colour.  Rank: 2 waiting owner,
        3 anomaly/reconciliation, 4 subagent, 5 normal, 6 stale.
        (Rank 1 controlling-desktop and L3 come from activity /
        intent.)  Task is sanitized short label only."""
        now = _now()
        out: list[dict] = []

        def add(rank, agent_id, label, dot, started, kind,
                task="", operation="", marker=""):
            from .activity import sanitize_bubble_task
            out.append({
                "rank": rank, "kind": kind,
                "agent_id": agent_id or "",
                "display_name": self.agent_store.display_name(
                    agent_id or HISTORY_ID),
                "label": label, "dot": dot,
                "task": sanitize_bubble_task(task),
                "operation": sanitize_bubble_task(
                    operation or label)[:12],
                "marker": sanitize_bubble_task(marker),
                "started_at": started or now,
            })

        def task_of(op):
            t = self._tasks.get(op.get("task_id") or "")
            return (op.get("intent") or
                    (t.get("title") if t else "") or "")

        with self._lock:
            self._ensure_loaded()
            tasks = list(self._tasks.values())
            for task in tasks:
                self._refresh_stale_locked(task)
            ops = list(self._operations.values())
            # Waiting owner.
            for task in tasks:
                if task.get("status") == "waiting_user":
                    add(2, task_owner(task), "等你", "amber",
                        task.get("updated_at")
                        or task.get("created_at"), "waiting",
                        task=task.get("title") or "",
                        operation="等你批准")
            # Anomaly: pending reconciliation first, then latest
            # failed/rejected operation (until a newer op lands).
            pending = [o for o in ops
                       if (o.get("reconciliation") or {}).get(
                           "state") == "needed"]
            for op in pending:
                add(3, op.get("agent_id"), "待核对", "red",
                    op.get("started_at"), "reconciliation",
                    task=task_of(op))
            if ops:
                latest = max(ops, key=lambda o: o.get(
                    "started_at") or 0)
                if latest.get("status") in ("failed", "rejected") \
                        and now - (latest.get("finished_at")
                                   or latest.get("started_at")
                                   or now) <= SESSION_IDLE_SECONDS:
                    add(3, latest.get("agent_id"), "操作失败",
                        "red", latest.get("started_at"), "failed",
                        task=task_of(latest))
            # Subagents: active child tasks grouped by responsible
            # agent; count only, names/detail in panel.
            groups: dict[str, list[dict]] = {}
            for task in tasks:
                if task.get("status") in TERMINAL:
                    continue
                if not (task.get("parent_task_id")
                        or task.get("claimed_actor_id")):
                    continue
                if task.get("status") in (
                        "waiting_user", "needs_reconciliation",
                        "stale"):
                    continue
                groups.setdefault(task_owner(task), []).append(task)
            for owner, children in groups.items():
                label = "子代理" if len(children) == 1 else \
                    f"{len(children)}个子代理"
                add(4, owner, label, "blue",
                    min(t.get("created_at") or now
                        for t in children), "subagent",
                    task=max(children, key=lambda t:
                             t.get("last_activity_at")
                             or t.get("created_at") or 0)
                    .get("title") or "",
                    operation="处理任务", marker=label)
            # Normal: running operation, else active main task.
            running = [o for o in ops
                       if o.get("status") == "running"
                       and now - (o.get("started_at") or now)
                       <= self.stale_seconds]
            for op in running:
                task = self._tasks.get(op.get("task_id") or "")
                if task and (task.get("parent_task_id")
                             or task.get("claimed_actor_id")):
                    continue  # subagent rank covers it
                add(5, op.get("agent_id"),
                    (op.get("title") or "操作")[:12], "blue",
                    op.get("started_at"), "normal",
                    task=task_of(op))
            for task in tasks:
                if task.get("status") in (
                        "registered", "active", "offered"):
                    if task.get("parent_task_id") or \
                            task.get("claimed_actor_id"):
                        continue
                    add(5, task_owner(task), "操作", "blue",
                        task.get("created_at"), "normal",
                        task=task.get("title") or "",
                        operation="处理任务")
            # Stale: was active, no fresh signal.
            stale_tasks = [t for t in tasks
                           if t.get("status") == "stale"
                           and now - (t.get("last_activity_at")
                                      or t.get("updated_at")
                                      or t.get("created_at")
                                      or now) <= 3600]
            for task in stale_tasks:
                add(6, task_owner(task), "状态过期", "grey",
                    task.get("created_at"), "stale",
                    task=task.get("title") or "")
            if ops and not running:
                latest = max(ops, key=lambda o: o.get(
                    "started_at") or 0)
                age = now - (latest.get("finished_at")
                             or latest.get("started_at") or now)
                if latest.get("status") == "running" or \
                        SESSION_IDLE_SECONDS < age <= 3600:
                    if latest.get("status") not in (
                            "failed", "rejected"):
                        add(6, latest.get("agent_id"),
                            "状态过期", "grey",
                            latest.get("started_at"), "stale",
                            task=task_of(latest))
        return sorted(out, key=lambda c: (c["rank"],
                                          c["started_at"]))

    def activity_list(self) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            agents = sorted({o.get("agent_id")
                             for o in self._operations.values()
                             if o.get("agent_id")})
        return [a for a in (self.derived_activity(x)
                            for x in agents) if a]

    def sessions(self, limit: int = 50) -> list[dict]:
        """Auto-grouped operation sessions, display/search only.
        Explicitly not Tasks: no lifecycle, no authorization."""
        with self._lock:
            self._ensure_loaded()
            groups: dict[str, list[dict]] = {}
            for op in self._operations.values():
                groups.setdefault(op.get("session_id") or "",
                                  []).append(op)
            out = []
            for sid, ops in groups.items():
                if not sid:
                    continue
                ops.sort(key=lambda o: o.get("started_at") or 0)
                first, last = ops[0], ops[-1]
                out.append({
                    "session_id": sid, "is_task": False,
                    "label": "自动分组（非任务）",
                    "agent_id": last.get("agent_id"),
                    "display_name": self.agent_store.display_name(
                        last.get("agent_id") or HISTORY_ID),
                    "instance_id": last.get("instance_id", ""),
                    "operation_count": len(ops),
                    "operation_ids": [o["id"] for o in ops],
                    "started_at": _iso(first.get("started_at")),
                    "last_activity_at": _iso(
                        last.get("finished_at")
                        or last.get("started_at")),
                    "intent": next(
                        (o["intent"] for o in reversed(ops)
                         if o.get("intent")), ""),
                    "pending_reconciliation": len([
                        o for o in ops
                        if (o.get("reconciliation") or {}).get(
                            "state") == "needed"]),
                })
            out.sort(key=lambda g: g["last_activity_at"] or "",
                     reverse=True)
            return out[:max(1, min(200, limit))]

    def timeline(self, limit: int = 100) -> list[dict]:
        """Operations (taskless + task-linked) merged with old
        task executions, newest first, deduped by id."""
        with self._lock:
            self._ensure_loaded()
            rows = []
            seen = set()
            for op in self._operations.values():
                task = self._tasks.get(op.get("task_id") or "")
                if task:
                    self._refresh_stale_locked(task)
                row = self._public_operation(op)
                row.update({
                    "task_status": task["status"] if task else None,
                    "parent_task_id":
                        task.get("parent_task_id") if task else None,
                    "depth": int(task.get("depth") or 0)
                             if task else 0,
                    "claimed_actor_id":
                        task.get("claimed_actor_id", "")
                        if task else "",
                    **self.actor_fields(task),
                    "requires_gui": bool(task and
                                         task.get("requires_gui")),
                })
                rows.append(row)
                seen.add(op["id"])
            for task in self._tasks.values():
                self._refresh_stale_locked(task)
                for ex in task.get("executions", []):
                    if ex.get("id") in seen:
                        continue
                    rows.append({**ex, "operation_id": ex.get("id"),
                                 "task_title": task["title"],
                                 "task_status": task["status"],
                                 "parent_task_id":
                                     task.get("parent_task_id"),
                                 "depth": int(task.get("depth")
                                              or 0),
                                 "claimed_actor_id":
                                     task.get("claimed_actor_id",
                                              ""),
                                 **self.actor_fields(task),
                                 "owner_agent_id": task_owner(task),
                                 "owner_display_name":
                                     self.agent_store.display_name(
                                         task_owner(task)),
                                 "agent_id": ex.get("agent_id")
                                 or task_owner(task),
                                 "requires_gui": bool(
                                     task.get("requires_gui"))})
            rows.sort(key=lambda r: r.get("started_at") or 0,
                      reverse=True)
            return rows[:max(1, min(500, limit))]

    def stats(self) -> dict:
        """Trusted counts derived server-side from recorded
        executions only. Agent self-reports never feed this; no
        scoring/ranking — raw counts for owner/agent review."""
        with self._lock:
            self._ensure_loaded()
            per_task = {}
            per_agent: dict[str, dict] = {}

            def agent_row(agent_id: str) -> dict:
                return per_agent.setdefault(agent_id, {
                    "agent_id": agent_id,
                    "display_name": agent_store.display_name(agent_id),
                    "tasks": 0, "open_tasks": 0,
                    "completed_tasks": 0, "failed_tasks": 0,
                    "executions": 0, "failed": 0, "unconfirmed": 0,
                    "pending_reconciliation": 0, "screenshots": 0,
                    "intent_operations": 0, "intent_l1": 0,
                    "intent_l2": 0, "intent_l3": 0,
                    "rejected_unregistered": 0, "would_reject": 0,
                    "instances": []})

            totals = {"executions": 0, "operations": 0,
                      "taskless_operations": 0,
                      "success_insufficient_verification": 0,
                      "rejected_unregistered": 0,
                      "would_reject": 0, "failed": 0,
                      "unconfirmed": 0, "pending_reconciliation": 0,
                      "screenshots": 0, "intent_operations": 0,
                      "intent_l1": 0, "intent_l3": 0,
                      "tasks": len(self._tasks),
                      "open_tasks": 0}
            for task in self._tasks.values():
                self._refresh_stale_locked(task)
                arow = agent_row(task_owner(task))
                arow["tasks"] += 1
                arow["pending_reconciliation"] += len(
                    _pending_recon(task))
                if task.get("status") not in TERMINAL:
                    totals["open_tasks"] += 1
                    arow["open_tasks"] += 1
                elif task.get("status") == "completed":
                    arow["completed_tasks"] += 1
                elif task.get("status") == "failed":
                    arow["failed_tasks"] += 1
                row = {"task_id": task["id"], "title": task["title"],
                       "status": task["status"],
                       "parent_task_id": task.get("parent_task_id"),
                       "depth": int(task.get("depth") or 0),
                       "executions": 0, "failed": 0, "unconfirmed": 0,
                       "screenshots": 0,
                       "pending_reconciliation":
                           len(_pending_recon(task))}
                for ex in task.get("executions", []):
                    totals["executions"] += 1
                    row["executions"] += 1
                    erow = agent_row(ex.get("agent_id")
                                     or task_owner(task))
                    erow["executions"] += 1
                    _inst = ex.get("instance_id")
                    if _inst and _inst not in erow["instances"] \
                            and len(erow["instances"]) < 20:
                        erow["instances"].append(_inst)
                    if ex.get("rejected_unregistered"):
                        erow["rejected_unregistered"] += 1
                    if ex.get("would_reject"):
                        erow["would_reject"] += 1
                    if ex.get("outcome") == "failed":
                        erow["failed"] += 1
                    if (ex.get("evidence") or {}).get(
                            "effect_status") in (
                            "not_confirmed", "violated", "unknown"):
                        erow["unconfirmed"] += 1
                    _op = ex.get("operation") or {}
                    if _op:
                        erow["intent_operations"] += 1
                        _lane = str(_op.get("lane") or "").lower()
                        if _lane in ("l1", "l2", "l3"):
                            erow[f"intent_{_lane}"] += 1
                    if ex.get("kind") == "screenshot":
                        erow["screenshots"] += 1
                    if ex.get("rejected_unregistered"):
                        totals["rejected_unregistered"] += 1
                    if ex.get("would_reject"):
                        totals["would_reject"] += 1
                    if ex.get("outcome") == "failed":
                        totals["failed"] += 1; row["failed"] += 1
                    eff = (ex.get("evidence") or {}).get(
                        "effect_status")
                    if eff in ("not_confirmed", "violated",
                               "unknown"):
                        totals["unconfirmed"] += 1
                        row["unconfirmed"] += 1
                    op = ex.get("operation") or {}
                    if op:
                        totals["intent_operations"] += 1
                        if op.get("lane") == "L1":
                            totals["intent_l1"] += 1
                        if op.get("lane") == "L3":
                            totals["intent_l3"] += 1
                    if ex.get("kind") == "screenshot":
                        totals["screenshots"] += 1
                        row["screenshots"] += 1
                totals["pending_reconciliation"] += \
                    row["pending_reconciliation"]
                if row["executions"]:
                    per_task[task["id"]] = row
            # Taskless operations are not in any task's executions:
            # count them (and category totals) here, once.
            for op in self._operations.values():
                totals["operations"] += 1
                if op.get("verification_category") == \
                        "success_insufficient_verification":
                    totals["success_insufficient_verification"] += 1
                if op.get("task_id"):
                    continue
                totals["taskless_operations"] += 1
                totals["executions"] += 1
                erow = agent_row(op.get("agent_id") or HISTORY_ID)
                erow["executions"] += 1
                erow["operations"] = erow.get("operations", 0) + 1
                erow["taskless_operations"] = \
                    erow.get("taskless_operations", 0) + 1
                if (op.get("reconciliation") or {}).get(
                        "state") == "needed":
                    totals["pending_reconciliation"] += 1
                    erow["pending_reconciliation"] += 1
                if op.get("outcome") == "failed":
                    totals["failed"] += 1
                    erow["failed"] += 1
                if op.get("rejected_unregistered"):
                    totals["rejected_unregistered"] += 1
                    erow["rejected_unregistered"] += 1
                if op.get("would_reject"):
                    totals["would_reject"] += 1
                    erow["would_reject"] += 1
                if (op.get("evidence") or {}).get(
                        "effect_status") in (
                        "not_confirmed", "violated", "unknown"):
                    totals["unconfirmed"] += 1
                    erow["unconfirmed"] += 1
                if op.get("kind") == "screenshot":
                    totals["screenshots"] += 1
                    erow["screenshots"] += 1
                _op = op.get("operation") or {}
                if _op:
                    totals["intent_operations"] += 1
                    erow["intent_operations"] += 1
                    _lane = str(_op.get("lane") or "").lower()
                    if _lane in ("l1", "l2", "l3"):
                        erow[f"intent_{_lane}"] += 1
                    if _op.get("lane") == "L1":
                        totals["intent_l1"] += 1
                    if _op.get("lane") == "L3":
                        totals["intent_l3"] += 1
            for arow in per_agent.values():
                arow.setdefault("operations", 0)
                arow.setdefault("taskless_operations", 0)
            # Presence counters (lease time/conflicts) merge in:
            # still server-derived, still no scoring.
            for agent_id, arow in per_agent.items():
                counters = presence_store.agent_presence(
                    agent_id)["counters"]
                for key in ("gui_lease_acquisitions",
                            "gui_lease_seconds", "gui_busy_conflicts",
                            "takeover_rejections"):
                    arow[key] = counters.get(key, 0)
            return {"source": "server-derived",
                    "totals": totals,
                    "per_agent": sorted(per_agent.values(),
                                        key=lambda r: r["agent_id"]),
                    "per_task": sorted(
                        per_task.values(),
                        key=lambda r: -r["executions"])[:50]}

    def task_tree(self, limit: int = 100) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            nodes = {}
            for task in self._tasks.values():
                self._refresh_stale_locked(task)
                node = self._public(task)
                node["children"] = []
                nodes[task["id"]] = node
            roots = []
            for node in nodes.values():
                parent = nodes.get(node.get("parent_task_id") or "")
                if parent is not None:
                    parent["children"].append(node)
                else:
                    roots.append(node)
            for node in nodes.values():
                node["children"].sort(
                    key=lambda n: n.get("created_at") or "")
            roots.sort(key=lambda n: n.get("updated_at") or "",
                       reverse=True)
            return roots[:max(1, min(200, limit))]

    def active_task(self) -> dict | None:
        """Task for the bubble: the GUI lease holder's task when
        someone is actually driving, else most recently active."""
        with self._lock:
            self._ensure_loaded()
            candidates = []
            for task in self._tasks.values():
                self._refresh_stale_locked(task)
                if task.get("status") not in TERMINAL:
                    candidates.append(task)
            if not candidates:
                # Recently finished task still worth showing briefly.
                done = [t for t in self._tasks.values()
                        if t.get("status") in TERMINAL
                        and _now() - (t.get("updated_at") or 0) < 30]
                candidates = done
            if not candidates:
                return None
            lease = gui_lease.current()
            task = None
            if lease:
                task = next(
                    (t for t in candidates
                     if t["id"] == lease.get("holder_task_id")), None)
                if task is None:
                    task = next(
                        (t for t in candidates
                         if task_owner(t)
                         == lease["holder_agent_id"]), None)
            if task is None:
                task = max(candidates,
                           key=lambda t: t.get("updated_at") or 0)
            out = self._public(task, full=True)
            out["open_task_count"] = len([
                t for t in candidates
                if t.get("status") not in TERMINAL])
            return out

    def _public(self, task: dict, full: bool = False) -> dict:
        out = {
            "id": task["id"], "title": task["title"],
            "status": task["status"],
            "temporary": bool(task.get("temporary")),
            "created_at": _iso(task.get("created_at")),
            "updated_at": _iso(task.get("updated_at")),
            "last_activity_at": _iso(task.get("last_activity_at")),
            "last_activity_age_seconds": round(
                max(0.0, _now() - (task.get("last_activity_at")
                                   or _now())), 1),
            "execution_count": len(task.get("executions", [])),
            "pending_reconciliation": len(_pending_recon(task)),
            "parent_task_id": task.get("parent_task_id"),
            "claimed_actor_id": task.get("claimed_actor_id", ""),
            **self.actor_fields(task),
            "auth_principal": task_owner(task),
            "owner_agent_id": task_owner(task),
            # Live lookup: panel rename reflects everywhere
            # (bubble/timeline/mailbox), not the creation snapshot.
            "owner_display_name": self.agent_store.display_name(
                task_owner(task)),
            "claimed_mismatch": bool(task.get("claimed_mismatch")),
            "delegation_note": task.get("delegation_note", ""),
            "depth": int(task.get("depth") or 0),
            "assignee_agent_id": task.get("assignee_agent_id"),
            "delegated_from_agent_id":
                task.get("delegated_from_agent_id"),
            "delegated_from_display_name": (
                self.agent_store.display_name(
                    task["delegated_from_agent_id"])
                if task.get("delegated_from_agent_id") else None),
            "delegation_state": task.get("delegation_state"),
            "delegation_needs_gui":
                bool(task.get("delegation_needs_gui")),
            "decline_reason": task.get("decline_reason", ""),
            "requires_gui": bool(task.get("requires_gui")),
            "instance_id": task.get("instance_id", ""),
            "archived_at": _iso(task.get("archived_at")),
            "archive_reason": task.get("archive_reason", ""),
            "closed_by": task.get("closed_by", ""),
        }
        if full:
            out["executions"] = task.get("executions", [])
        return out


store = ProtocolStore()

# ------------------------------------------------------------ routes
router = APIRouter()
AUTH = [Depends(require_auth)]


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    parent_task_id: str | None = None
    claimed_actor_id: str = ""
    delegation_note: str = ""
    requires_gui: bool = False


class TaskUpdate(BaseModel):
    status: str | None = None
    title: str | None = None


_INSTANCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


def _instance_id(request) -> str:
    raw = ""
    try:
        raw = request.headers.get("x-fastmesh-instance-id") or ""
    except Exception:
        raw = ""
    return raw if _INSTANCE_RE.match(raw) else ""


def _instance_from_headers(hdrs: dict) -> str:
    raw = hdrs.get("x-fastmesh-instance-id") or ""
    return raw if _INSTANCE_RE.match(raw) else ""


def intent_from_headers(hdrs: dict) -> str:
    """Optional intent statement (bubble display only, no
    admission/permission effect). SDK percent-encodes UTF-8."""
    from urllib.parse import unquote
    raw = hdrs.get("x-fastmesh-intent") or ""
    try:
        raw = unquote(raw)
    except Exception:
        pass
    return sanitize_text(raw, 200)


def _identity(request: Request):
    from .security import identity_from_request
    identity = identity_from_request(request)
    if identity is None:  # require_auth already ran; defensive
        raise HTTPException(401, detail="unauthorized")
    return identity


@router.post("/protocol/tasks", dependencies=AUTH)
def create_task(req: TaskCreate, request: Request):
    """Explicitly register a Task (optional since 0.10.38: only
    for delegation, long goals, owner-visible progress, or an
    explicit completion condition). Ordinary writes need no task;
    the server auto-records an Operation. When a task exists,
    pass its id as X-FastMesh-Task. Owned by your agent;
    other agents can read but not advance it (403)."""
    identity = _identity(request)
    if req.parent_task_id:
        store.owned_task(req.parent_task_id, identity)
    return {"ok": True, "task": store.create_task(
        req.title,
        parent_task_id=req.parent_task_id,
        claimed_actor_id=req.claimed_actor_id,
        delegation_note=req.delegation_note,
        owner_agent_id=identity.agent_id,
        owner_display_name=identity.display_name,
        requires_gui=req.requires_gui,
        instance_id=_instance_id(request))}


@router.get("/protocol/tasks", dependencies=AUTH)
def list_tasks(limit: int = 50):
    return {"ok": True, "tasks": store.list_tasks(limit)}


@router.get("/protocol/tasks/{task_id}", dependencies=AUTH)
def get_task(task_id: str):
    task = store.get_task(task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return {"ok": True, "task": task}


@router.post("/protocol/tasks/{task_id}/update", dependencies=AUTH)
def update_task(task_id: str, req: TaskUpdate, request: Request):
    """Status/title update."""
    store.owned_task(task_id, _identity(request))
    task = store.update_task(task_id, status=req.status,
                             title=req.title)
    if task is None:
        raise HTTPException(404, "task not found")
    return {"ok": True, "task": task}


@router.post("/protocol/tasks/{task_id}/complete", dependencies=AUTH)
def complete_task(task_id: str, request: Request):
    return update_task(task_id, TaskUpdate(status="completed"),
                       request)


@router.post("/protocol/tasks/{task_id}/cancel", dependencies=AUTH)
def cancel_task(task_id: str, request: Request):
    return update_task(task_id, TaskUpdate(status="cancelled"),
                       request)



@router.get("/protocol/operations", dependencies=AUTH)
def list_operations(limit: int = 100, agent_id: str | None = None,
                    status: str | None = None,
                    session_id: str | None = None):
    return {"ok": True, "operations": store.list_operations(
        limit, agent_id=agent_id, status=status,
        session_id=session_id)}


@router.get("/protocol/operations/{operation_id}",
            dependencies=AUTH)
def get_operation(operation_id: str):
    op = store.get_operation(operation_id)
    if op is None:
        raise HTTPException(404, "operation not found")
    return {"ok": True, "operation": op}


class OperationReconcileRequest(BaseModel):
    action: str  # confirm | void
    note: str = ""


@router.post("/protocol/operations/{operation_id}/reconcile",
             dependencies=AUTH)
def reconcile_operation(operation_id: str,
                        req: OperationReconcileRequest,
                        request: Request):
    """Resolve a pending-reconciliation operation after checking
    reality. Unblocks replay of that operation (and completion
    of a linked task); other work was never frozen."""
    op = store.reconcile_operation(
        operation_id, req.action, req.note,
        identity=_identity(request))
    if op is None:
        raise HTTPException(404, "operation not found")
    return {"ok": True, "operation": op}


@router.get("/protocol/activity", dependencies=AUTH)
def protocol_activity():
    """Derived activity per agent (from operations only)."""
    return {"ok": True, "activity": store.derived_activity(),
            "agents": store.activity_list()}


@router.get("/protocol/sessions", dependencies=AUTH)
def protocol_sessions(limit: int = 50, detail: int = 0):
    """Auto-grouped sessions: display/search only, not Tasks.
    Summary rows by default (no operation_ids); detail=1 full."""
    rows = store.sessions(limit)
    if not detail:
        rows = [session_summary_row(r) for r in rows]
    return {"ok": True, "sessions": rows}


@router.get("/timeline", dependencies=AUTH)
def timeline(limit: int = 20, detail: int = 0):
    """Recent operations, newest first. Slim summary rows by
    default (~4KB for 20: id, agent, kind/title, status,
    verification_category, needs_reconciliation, timestamps,
    task/intent when present) + session summaries + derived
    activity + stats totals. detail=1 returns the full old
    payload (executions + operations with evidence, sessions
    with operation_ids, full stats). Full evidence for one
    row: GET /protocol/operations/{id}. The owner panel reads
    the store directly and always gets full data."""
    if detail:
        return {"ok": True, "executions": store.timeline(limit),
                "operations": store.list_operations(limit),
                "sessions": store.sessions(20),
                "activity": store.derived_activity(),
                "stats": store.stats()}
    return {"ok": True,
            "executions": [timeline_summary_row(r)
                           for r in store.timeline(limit)],
            "sessions": [session_summary_row(r)
                         for r in store.sessions(5)],
            "activity": store.derived_activity(),
            "stats": stats_summary(store.stats(),
                                   per_agent=False)}


@router.get("/protocol/stats", dependencies=AUTH)
def protocol_stats(detail: int = 0):
    """Trusted server-derived counts (operations, taskless
    operations, failed, unconfirmed, pending reconciliation).
    No agent self-reported metrics, no scoring. Slim by
    default (totals + compact per-agent counts); detail=1
    adds per_task rows and instance lists."""
    stats = store.stats()
    return {"ok": True,
            "stats": stats if detail else stats_summary(stats)}


@router.get("/protocol/tree", dependencies=AUTH)
def protocol_tree(limit: int = 100):
    """Task tree: roots with nested children (subtasks)."""
    return {"ok": True, "roots": store.task_tree(limit)}


@router.get("/agents/me", dependencies=AUTH)
def agent_me(request: Request):
    """Who this bound device is (server-derived identity)."""
    identity = _identity(request)
    from .config import current_exchange_dir
    return {"ok": True, "agent": identity.public(),
            "exchange_dir": str(current_exchange_dir(settings)),
            "gui_lease": gui_lease.current()}


@router.get("/agents", dependencies=AUTH)
def agents_list(request: Request):
    """Registry + presence facts (last request, current task,
    lease holder). No fake online state."""
    from .agents import agent_summaries
    out = agent_summaries(tasks=store.list_tasks(100))
    for row in out.get("agents", []):
        row["derived_activity"] = store.derived_activity(
            row["agent_id"])
    out["activity"] = store.derived_activity()
    return {"ok": True, **out}


@router.get("/gui/lease", dependencies=AUTH)
def gui_lease_status(request: Request):
    return {"ok": True, "gui_lease": gui_lease.current(),
            "agent": _identity(request).public()}


@router.post("/gui/lease/release", dependencies=AUTH)
def gui_lease_release(request: Request):
    """Release MY GUI lease (agents cannot release each other's;
    the owner force-releases from the panel)."""
    identity = _identity(request)
    released = gui_lease.release(agent_id=identity.agent_id,
                                 reason="explicit")
    return {"ok": True, "released": released,
            "gui_lease": gui_lease.current()}


# ------------------------------------------------- recording middleware
# Controlled writes recorded as Operations. Read-only exempt.
_WRITE_RULES = [
    (re.compile(r"^/gui/(click|type|key|move|scroll|drag|focus|launch|"
                r"sequence|window-action|window-close|"
                r"request-resume)$"), "gui"),
    (re.compile(r"^/gui/element/(click|focus)$"), "gui"),
    (re.compile(r"^/act(/sequence)?$"), "gui"),
    (re.compile(r"^/gui/clipboard$"), "gui"),
    (re.compile(r"^/exec(/stream)?$"), "exec"),
    (re.compile(r"^/files/(upload-raw|upload-archive|text-write)$"),
     "file"),
    (re.compile(r"^/files/upload-session/(init|[^/]+/complete|"
                r"[^/]+/chunks/\d+)$"), "file"),
    (re.compile(r"^/files/upload-session/[^/]+$"), "file"),
    (re.compile(r"^/system/process-kill$"), "process"),
    (re.compile(r"^/events/adapters/[^/]+/(enable|disable)$"),
     "config"),
]
# Exempt by classification: read-only GETs, /screenshot + /wait
# (observation; screenshot still counted), /protocol/* (task/
# operation management itself), /intent (records its own Operation
# with lane semantics), /mailbox/* (coordination, owner-visible),
# /events/ingest (local hook scripts, cannot act).

def _query_param(scope, name: str) -> str | None:
    qs = scope.get("query_string", b"").decode("utf-8", "replace")
    for pair in qs.split("&"):
        if pair.startswith(name + "="):
            from urllib.parse import unquote_plus
            return unquote_plus(pair[len(name) + 1:]) or None
    return None


def _query_task(scope) -> str | None:
    return _query_param(scope, "task_id")


def _write_kind(method: str, path: str) -> str | None:
    if method.upper() not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    if path == "/gui/clipboard" and method.upper() != "POST":
        return None
    for pattern, kind in _WRITE_RULES:
        if pattern.match(path):
            return kind
    return None


_REJECTED_STATUSES = (400, 403, 404, 409, 413, 422, 423, 429)


def _execution_outcome(status: int, payload) -> str:
    """Execution dimension from the handler's own result — HTTP
    200 alone never proves success (exec nonzero exit = failed)."""
    if isinstance(payload, dict):
        rc = payload.get("returncode")
        if rc is not None and rc != 0:
            return "failed"
        st = payload.get("status")
        if st in ("done", "failed", "interrupted", "unknown",
                  "running", "detached"):
            return st
        if payload.get("ok") is False:
            return "failed"
    if status in _REJECTED_STATUSES:
        return "rejected"
    if status >= 400:
        return "failed"
    return "done"


def _default_evidence(kind: str, path: str, payload,
                      body_json: dict | None, scope) -> dict:
    """Server default verify templates (0.10.38): applied without
    any agent declaration. Verifies OPERATION success only; goal
    stays not_assessed. No semantic postcondition knowable ->
    effect_status=insufficient (its own category, no recon)."""
    payload = payload if isinstance(payload, dict) else {}
    body_json = body_json or {}
    insufficient = {"effect_status": "insufficient",
                    "template": "none",
                    "source": "default-template"}
    try:
        if path == "/files/text-write" or \
                path.startswith("/files/upload-session/") and \
                path.endswith("/complete"):
            target = payload.get("path") or body_json.get("path")
            expected = (payload.get("sha256") or "").lower()
            if target and expected:
                from pathlib import Path
                data = Path(str(target)).read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                return {
                    "effect_status": "confirmed"
                    if digest == expected else "violated",
                    "template": "file_hash_readback",
                    "condition": {"kind": "file_hash",
                                  "path": str(target),
                                  "sha256": expected},
                    "observed": {"sha256": digest,
                                 "size": len(data)},
                    "source": "file", "freshness": "just_observed"}
        if path == "/files/upload-raw":
            target = _query_param(scope, "path") or payload.get("path")
            size = payload.get("size")
            if target and size is not None:
                from pathlib import Path
                actual = Path(str(target)).stat().st_size
                return {
                    "effect_status": "confirmed"
                    if actual == size else "violated",
                    "template": "file_size_readback",
                    "observed": {"size": actual},
                    "source": "file", "freshness": "just_observed"}
        if path == "/files/upload-archive":
            count = payload.get("count")
            if count is not None:
                return {"effect_status": "confirmed",
                        "template": "archive_extracted_count",
                        "observed": {"count": count},
                        "source": "file",
                        "freshness": "just_observed"}
        if path.startswith("/files/upload-session"):
            if payload.get("received_chunks") is not None or \
                    payload.get("session_id"):
                return {"effect_status": "confirmed",
                        "template": "upload_session_state",
                        "source": "file",
                        "freshness": "just_observed"}
        if path in ("/exec", "/exec/stream"):
            if payload.get("returncode") is not None:
                return {"effect_status": "confirmed",
                        "template": "exec_exit_code",
                        "observed": {
                            "returncode": payload["returncode"]},
                        "source": "process",
                        "freshness": "just_observed"}
            return {**insufficient, "template": "exec_exit_code",
                    "observed": "no exit code yet (running/detached)"}
        if path == "/system/process-kill":
            pid = body_json.get("pid") or payload.get("pid")
            if pid:
                from .core import psutil
                if psutil is not None:
                    alive = psutil.pid_exists(int(pid))
                    return {
                        "effect_status": "not_confirmed"
                        if alive else "confirmed",
                        "template": "process_gone",
                        "observed": {"pid": pid, "exists": alive},
                        "source": "process",
                        "freshness": "just_observed"}
        if path == "/gui/clipboard":
            text = body_json.get("text")
            if isinstance(text, str):
                from .clipboard import get_clipboard_text
                current = get_clipboard_text()
                if current is not None:
                    match = hashlib.sha256(
                        current.encode()).hexdigest() == \
                        hashlib.sha256(text.encode()).hexdigest()
                    return {
                        "effect_status": "confirmed" if match
                        else "not_confirmed",
                        "template": "clipboard_hash_readback",
                        "source": "clipboard",
                        "freshness": "just_observed"}
        if path == "/gui/focus" or path == "/gui/element/focus":
            state = payload.get("state") or {}
            if state.get("foreground_hwnd") or \
                    payload.get("focused") or payload.get("ok"):
                return {"effect_status": "confirmed",
                        "template": "focus_foreground",
                        "source": "window",
                        "freshness": "just_observed"}
        if path == "/gui/launch":
            if payload.get("pid") or payload.get("window"):
                return {"effect_status": "confirmed",
                        "template": "launch_process_or_window",
                        "source": "process/window",
                        "freshness": "just_observed"}
    except Exception:
        return {**insufficient, "observed": "default verify "
                                            "could not run"}
    return insufficient


def _mailbox_unread_for(scope) -> int:
    """Piggyback count (0.10.39): cached mailbox unread for
    the authenticated agent, so writes double as inbox check."""
    identity = (scope or {}).get("fastmesh_identity")
    if identity is None:
        return 0
    try:
        from .mailbox import store as mailbox_store
        return mailbox_store.unread_count(identity.agent_id)
    except Exception:
        return 0


async def _send_json(send, status: int, obj: dict):
    body = json.dumps(obj, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length",
                             str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


def _reject_result(task_state: str = "none",
                   operation_id: str | None = None,
                   detail: bool = False) -> dict:
    if detail:
        return {"transport": "rejected",
                "execution": "rejected",
                "verification": "not_requested",
                "verification_category": "rejected",
                "goal": "not_assessed", "task": task_state,
                "operation": "rejected"}
    return {"status": "rejected",
            "verification_category": "rejected",
            "needs_reconciliation": False,
            "operation_id": operation_id}


class ProtocolMiddleware:
    """Operation-first admission (0.10.38): identity/capability
    check, optional-task validation (wrong id rejected, never
    downgraded), replay block for pending-reconciliation ops,
    Operation persisted BEFORE the handler runs, finished with
    default-template verification afterwards."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "")
        path = scope.get("path", "")
        kind = _write_kind(method, path)
        headers0 = {k.decode("latin-1").lower():
                    v.decode("latin-1")
                    for k, v in scope.get("headers", [])}
        client = scope["client"][0] if scope.get("client") else ""
        if kind is None:
            cap = capability_for_route(method, path)
            if cap:
                ident0 = identity_from_headers(
                    headers0, client_ip=client)
                if ident0 is not None and not ident0.has(cap):
                    await _send_json(send, 403, {
                        "ok": False,
                        "code": "READONLY_AGENT"
                                if ident0.readonly
                                else "CAPABILITY_DENIED",
                        "message": "capability not granted: "
                                   f"{cap}",
                        "capability": cap,
                        "agent_id": ident0.agent_id,
                        "do_not_retry": True,
                        "instruction": "你的详细设置里没有勾选这项"
                            f"能力（{cap}），服务端已在执行前"
                            "拒绝。需要开通请主人在面板 Agent "
                            "页勾选，不要换接口绕过。",
                        "result": _reject_result(
                            detail=wants_detail(scope))})
                    return
            if path == "/screenshot" and method.upper() == "POST":
                await self._screenshot(scope, receive, send,
                                       headers0, client)
                return
            await self.app(scope, receive, send)
            return

        identity = identity_from_headers(headers0, client_ip=client)
        scope = {**scope, "fastmesh_identity": identity}
        if identity is None:
            # Fall through to normal 401/403; no operation for
            # unauthenticated callers.
            await self.app(scope, receive, send)
            return

        # Buffer small bodies: fingerprint + task_id/request_id/
        # intent from JSON. Large uploads stream untouched and
        # fingerprint by method+path+length.
        body_bytes = b""
        buffered = False
        try:
            length = int(headers0.get("content-length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= 1048576:
            parts = []
            while True:
                message = await receive()
                if message["type"] == "http.request":
                    parts.append(message.get("body", b""))
                    if not message.get("more_body"):
                        break
                elif message["type"] == "http.disconnect":
                    break
            body_bytes = b"".join(parts)
            buffered = True
            replayed = {"sent": False}
            original_receive = receive

            async def receive_replay():
                if not replayed["sent"]:
                    replayed["sent"] = True
                    return {"type": "http.request",
                            "body": body_bytes, "more_body": False}
                return await original_receive()
            receive = receive_replay
        body_json = None
        if body_bytes:
            try:
                parsed = json.loads(body_bytes)
                body_json = parsed if isinstance(parsed, dict) \
                    else None
            except Exception:
                body_json = None
        task_id = headers0.get("x-fastmesh-task") \
            or _query_task(scope) \
            or (body_json or {}).get("task_id")
        request_id = headers0.get("x-fastmesh-request-id") \
            or _query_param(scope, "request_id") \
            or (body_json or {}).get("request_id")
        intent = intent_from_headers(headers0) \
            or sanitize_text(_query_param(scope, "intent") or "",
                             200) \
            or sanitize_text((body_json or {}).get("intent") or "",
                             200)
        instance_id = _instance_from_headers(headers0)
        op_target = operation_target(
            path, body_json,
            {k: _query_param(scope, k)
             for k in ("path", "name", "title")})
        if buffered and body_bytes:
            fingerprint = hashlib.sha256(
                f"{method} {path}\n".encode()
                + body_bytes).hexdigest()
        elif length:
            fingerprint = hashlib.sha256(
                f"{method} {path} len={length} "
                f"q={scope.get('query_string', b'').decode('utf-8', 'replace')}"
                .encode()).hexdigest()
        else:
            fingerprint = hashlib.sha256(
                f"{method} {path}".encode()).hexdigest()

        def record_rejected(reason: str) -> dict | None:
            try:
                op = store.begin_operation(
                    None, kind=kind,
                    summary=f"{method} {path} -> rejected "
                            f"({reason})",
                    method=method, path=path,
                    agent_id=identity.agent_id,
                    instance_id=instance_id, intent=intent,
                    request_id=request_id, target=op_target,
                    fingerprint=fingerprint)
                return store.finish_operation(
                    op["id"], outcome="rejected",
                    transport="rejected", recon=False)
            except Exception:
                logger.exception("protocol: record failed")
                return None

        # 1) Identity-card capability (authoritative, pre-exec).
        cap = capability_for_route(method, path)
        if cap and not identity.has(cap):
            ex = record_rejected(f"capability {cap} not granted")
            await _send_json(send, 403, {
                "ok": False,
                "code": "READONLY_AGENT" if identity.readonly
                        else "CAPABILITY_DENIED",
                "message": f"capability not granted: {cap}",
                "capability": cap, "agent_id": identity.agent_id,
                "operation_id": ex["id"] if ex else None,
                "do_not_retry": True,
                "instruction": "你的详细设置里没有勾选这项能力"
                    f"（{cap}），服务端已在执行前拒绝。需要"
                    "开通请主人在面板 Agent 页勾选，不要换"
                    "接口绕过。",
                "result": _reject_result(
                    operation_id=ex["id"] if ex else None,
                    detail=wants_detail(scope))})
            return
        # 2) Optional task: wrong id rejected, never downgraded.
        task = None
        if task_id:
            try:
                task = store.validate_task_for_write(task_id,
                                                     identity)
            except HTTPException as exc:
                ex = record_rejected(
                    f"invalid task_id: "
                    f"{(exc.detail or {}).get('code', exc.status_code) if isinstance(exc.detail, dict) else exc.status_code}")
                detail = exc.detail if isinstance(
                    exc.detail, dict) else {
                    "ok": False, "message": str(exc.detail)}
                await _send_json(send, exc.status_code, {
                    **detail,
                    "operation_id": ex["id"] if ex else None,
                    "result": _reject_result(
                        "not_owned" if exc.status_code == 403
                        else "invalid",
                        operation_id=ex["id"] if ex else None,
                        detail=wants_detail(scope))})
                return
        # 3) Pending-reconciliation replay block (this op only).
        # exec/stream resume (after_seq) is a read-resume, exempt.
        resume = path == "/exec/stream" and (
            _query_param(scope, "after_seq") is not None
            or (body_json or {}).get("after_seq") is not None)
        if not resume:
            pending = store.pending_replay(
                identity.agent_id, request_id, fingerprint,
                dedupe_route=path in (
                    "/gui/click", "/gui/type", "/gui/sequence",
                    "/gui/launch", "/files/text-write",
                    "/exec", "/exec/stream"))
            if pending is not None:
                ex = record_rejected(
                    "replay blocked: reconciliation required")
                await _send_json(send, 409, {
                    "ok": False,
                    "code": "RECONCILIATION_REQUIRED",
                    "message": "identical operation is pending "
                               "reconciliation; replay blocked",
                    "operation_id": pending["id"],
                    "pending_operation_id": pending["id"],
                    "rejected_operation_id":
                        ex["id"] if ex else None,
                    "do_not_retry": True,
                    "instruction": "上一次相同操作结果未确认，"
                        "已进入待核对，禁止盲目重放。先核对真实"
                        "状态，再 POST /protocol/operations/"
                        f"{pending['id']}/reconcile "
                        "{action: confirm|void}；其他操作不受"
                        "影响，可以继续。",
                    "result": _reject_result(
                        task["status"] if task else "none",
                        operation_id=pending["id"],
                        detail=wants_detail(scope))})
                return
        # 4) Operation first: persist before execution.
        try:
            op = store.begin_operation(
                task["id"] if task else None, kind=kind,
                summary=f"{method} {path}",
                method=method, path=path,
                agent_id=identity.agent_id,
                instance_id=instance_id, intent=intent,
                request_id=request_id, target=op_target,
                fingerprint=fingerprint)
        except Exception:
            logger.exception("protocol: operation begin failed")
            await _send_json(send, 500, {
                "ok": False, "code": "OPERATION_RECORD_FAILED",
                "message": "could not persist operation record; "
                           "write not executed",
                "do_not_retry": False,
                "instruction": "服务端没能先落盘 Operation "
                    "记录，已拒绝执行（不退化为先执行后记录）。"
                    "稍后重试或请主人看面板日志。"})
            return
        scope = {**scope, "fastmesh_operation_id": op["id"]}
        if path == "/exec/stream":
            await self._exec_stream(scope, receive, send, op,
                                    body_json)
            return
        status_holder: dict = {}
        body_parts: list[bytes] = []
        buffered_out = {"on": True}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                status_holder["headers"] = message.get("headers", [])
                return
            if message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if buffered_out["on"]:
                    body_parts.append(chunk)
                    if sum(len(p) for p in body_parts) > 262144:
                        buffered_out["on"] = False
                        await _flush(send, status_holder, body_parts)
                        body_parts.clear()
                    elif not message.get("more_body"):
                        await self._finish(
                            send, scope, kind, path, op, body_json,
                            status_holder, b"".join(body_parts))
                    return
                await send(message)
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)
        if buffered_out["on"] and "status" in status_holder \
                and not body_parts:
            await self._finish(send, scope, kind, path, op,
                               body_json, status_holder, b"")

    async def _screenshot(self, scope, receive, send, headers0,
                          client):
        """Observation: counted as an operation, exempt from
        write admission; wrong task_id still rejected."""
        identity = identity_from_headers(headers0, client_ip=client)
        tid = headers0.get("x-fastmesh-task") or _query_task(scope)
        if identity is not None and tid:
            try:
                store.validate_task_for_write(tid, identity)
            except HTTPException as exc:
                detail = exc.detail if isinstance(
                    exc.detail, dict) else {
                    "ok": False, "message": str(exc.detail)}
                await _send_json(send, exc.status_code, detail)
                return
        started_s = _now()
        holder = {}

        async def shot_send(message):
            if message["type"] == "http.response.start":
                holder["status"] = message["status"]
            await send(message)
        await self.app(scope, receive, shot_send)
        if identity is not None and holder.get("status", 500) < 400:
            try:
                store.record_execution(
                    tid, kind="screenshot",
                    summary="POST /screenshot", outcome="done",
                    started_at=started_s, method="POST",
                    path="/screenshot",
                    evidence={"effect_status": "confirmed",
                              "template": "screenshot_captured",
                              "source": "screen"},
                    agent_id=identity.agent_id,
                    instance_id=_instance_from_headers(headers0),
                    intent=intent_from_headers(headers0))
            except Exception:
                logger.exception("protocol: record failed")

    async def _exec_stream(self, scope, receive, send, op,
                           body_json):
        holder: dict = {"tail": b""}

        async def stream_send(message):
            if message["type"] == "http.response.start":
                holder["status"] = message["status"]
                holder["dedup"] = dict(
                    (k.lower(), v) for k, v in
                    message.get("headers", [])).get(
                        b"x-fastmesh-deduplicated") == b"1"
            if message["type"] == "http.response.body":
                holder["tail"] = (holder["tail"] +
                                  message.get("body", b""))[-8192:]
            await send(message)
        await self.app(scope, receive, stream_send)
        st = holder.get("status", 500)
        if holder.get("dedup"):
            store.discard_operation(op["id"])
            return
        if st >= 400:
            outcome = _execution_outcome(st, None)
            evidence = None
        else:
            m = re.search(rb'"type":\s*"exit"[^}]*"status":'
                          rb'\s*"(\w+)"', holder["tail"])
            outcome = m.group(1).decode() if m else "running"
            evidence = {"effect_status": "confirmed",
                        "template": "exec_exit_code",
                        "source": "process"} if m else {
                        "effect_status": "insufficient",
                        "template": "exec_exit_code",
                        "observed": "stream ended before exit"}
        try:
            store.finish_operation(
                op["id"], outcome=outcome, evidence=evidence,
                summary=f"POST /exec/stream -> {st} {outcome}")
        except Exception:
            logger.exception("protocol: record failed")

    async def _finish(self, send, scope, kind, path, op, body_json,
                      status_holder, body: bytes):
        status = status_holder.get("status", 500)
        payload = None
        try:
            payload = json.loads(body) if body else None
        except Exception:
            payload = None
        deduplicated = isinstance(payload, dict) and \
            payload.get("deduplicated")
        if deduplicated:
            # Safe replay, not a new execution: drop the begun op,
            # point at the original operation if known.
            store.discard_operation(op["id"])
            original = store.find_operation_by_request(
                op.get("agent_id"), op.get("request_id"))
            if isinstance(payload, dict):
                payload = {**payload,
                           "operation_id":
                               original["id"] if original
                               else None,
                           "protocol_task_id": op.get("task_id")}
                body = json.dumps(payload,
                                  ensure_ascii=False).encode()
            await _flush(send, status_holder,
                         [body] if body else [])
            return
        outcome = _execution_outcome(status, payload)
        evidence = None
        if isinstance(payload, dict) and isinstance(
                payload.get("evidence"), dict) and \
                payload["evidence"].get("effect_status") not in (
                None, "not_requested"):
            evidence = payload["evidence"]
        elif outcome in ("done", "detached", "running",
                         "failed"):
            evidence = _default_evidence(kind, path, payload,
                                         body_json, scope)
        request_id = payload.get("request_id") \
            if isinstance(payload, dict) else None
        try:
            ex = store.finish_operation(
                op["id"], outcome=outcome, evidence=evidence,
                summary=f"{scope.get('method')} {path} -> "
                        f"{status} {outcome}",
                request_id=request_id)
            if isinstance(payload, dict):
                payload = {**payload,
                           "operation_id": ex["id"],
                           "execution_id": ex["id"],
                           "protocol_task_id": ex.get("task_id"),
                           "operation": {
                               "id": ex["id"],
                               "title": ex.get("title"),
                               "status": ex.get("status"),
                               "session_id": ex.get("session_id"),
                               "verification_category":
                                   ex.get("verification_category")},
                           "result": (ex["result"]
                                      if wants_detail(scope)
                                      else slim_result(ex)),
                           "mailbox_unread":
                               _mailbox_unread_for(scope)}
                body = json.dumps(payload,
                                  ensure_ascii=False).encode()
        except Exception:
            logger.exception("protocol: record failed")
        await _flush(send, status_holder, [body] if body else [])


async def _flush(send, status_holder, parts):
    headers = [(k, v) for k, v in status_holder.get("headers", [])
               if k.lower() != b"content-length"]
    body = b"".join(parts)
    headers.append((b"content-length", str(len(body)).encode()))
    await send({"type": "http.response.start",
                "status": status_holder.get("status", 500),
                "headers": headers})
    await send({"type": "http.response.body", "body": body})

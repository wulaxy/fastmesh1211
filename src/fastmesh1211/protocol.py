"""Operation protocol: Task / Execution / Evidence timeline (0.10.31).

P1: subtask tree (parent_task_id + delegation metadata:
claimed_actor_id is agent self-report, auth_principal is the
server-confirmed token holder — never conflated), parent
completion blocked by open children, trusted server-derived
stats (no agent self-reported metrics, no scoring).

Foundation layer below MCP/skills. HTTP stays stateless — no
Session, no heartbeat, no fake "connected". What the PC can prove
is recorded: a Task the owner asked for, Executions the host ran,
Evidence observed afterwards. Agent self-reported activity is a
timestamped hint only; the authoritative display never claims
"thinking" or "stuck".

Routes live under /protocol/* because /tasks/{id} already belongs
to exec jobs. Write operations accept ``X-FastMesh-Task: <id>``
header (preferred) or ``task_id`` in JSON body/query. Admission
(0.10.30): strict mode rejects a write without a valid registered
task BEFORE execution; audit mode allows it, records would_reject
and auto-creates a one-shot "未登记操作" temp task (deprecation
path for existing installs). Read-only calls, protocol task
management and hook event ingestion (own ingest token) are exempt.
There is no emergency bypass: a token holder registers a task
like any agent — the token alone is not an owner bypass.

Results are four separate dimensions, never one ambiguous done:
transport (HTTP reached the handler), execution (the operation
itself succeeded — a nonzero exec exit is failed even on HTTP
200), verification (evidence effect_status), task (protocol task
state after the call). Unconfirmed/violated/unknown outcomes enter
needs_reconciliation; the task cannot complete until each pending
execution is confirmed or voided.

Persistence: one JSON file in the data dir (same pattern as
gui-ops.json). Metadata is durable; summaries are sanitized and
capped; raw screenshots/clipboard/prompts are never stored.
Restart honesty: executions left ``running`` become ``unknown``,
non-terminal tasks become ``stale``.
"""
from __future__ import annotations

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
    LEGACY_ID,
    agent_store,
    capability_for_route,
    gui_lease,
    presence_store,
)
from .core import logger, settings
from .security import identity_from_headers, require_token

TASK_STATUSES = ("registered", "offered", "active", "waiting_user", "stale",
                 "needs_reconciliation",
                 "completed", "cancelled", "failed")
TERMINAL = ("completed", "cancelled", "failed")
EFFECT_STATUSES = ("confirmed", "not_confirmed", "violated",
                   "unknown", "not_requested")
MAX_TASKS = 300
MAX_EXECUTIONS_PER_TASK = 500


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
        return LEGACY_ID
    owner = task.get("owner_agent_id") or task.get("auth_principal")
    # Pre-0.10.34 tasks were created under the shared token.
    return LEGACY_ID if owner in (None, "", "token-holder") else owner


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
    def __init__(self, data_dir=None, stale_seconds: float | None = None):
        self._dir = data_dir
        self.agent_store = agent_store
        self._lock = threading.RLock()
        self._tasks: dict[str, dict] = {}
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
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return
        tasks = raw.get("tasks") if isinstance(raw, dict) else None
        if not isinstance(tasks, dict):
            return
        changed = False
        for tid, task in tasks.items():
            if not isinstance(task, dict):
                continue
            for ex in task.get("executions", []):
                if ex.get("outcome") == "running":
                    ex["outcome"] = "unknown"
                    ex["finished_at"] = ex.get("finished_at") or _now()
                    changed = True
                if _needs_recon(ex) and not ex.get("reconciliation"):
                    ex["reconciliation"] = {
                        "state": "needed",
                        "reason": _recon_reason(ex)}
                    changed = True
            if task.get("status") not in TERMINAL \
                    and task.get("status") != "offered":
                if _pending_recon(task):
                    task["status"] = "needs_reconciliation"
                else:
                    # Service restarted: we cannot prove the agent
                    # is still on it. Stale, not offline/failed.
                    task["status"] = "stale"
                changed = True
            self._tasks[tid] = task
        if changed:
            self._save_locked()

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"tasks": self._tasks},
                                      ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(self._path)
            try:
                self._mtime = self._path.stat().st_mtime
            except Exception:
                pass
        except Exception:
            logger.exception("protocol: failed to persist")

    def _prune_locked(self) -> None:
        if len(self._tasks) <= MAX_TASKS:
            return
        ordered = sorted(self._tasks.values(),
                         key=lambda t: t.get("updated_at") or 0)
        for task in ordered:
            if len(self._tasks) <= MAX_TASKS:
                break
            if task.get("status") in TERMINAL or task.get("temporary"):
                self._tasks.pop(task["id"], None)

    # ---------------------------------------------------------- tasks
    def create_task(self, title: str, *, temporary: bool = False,
                    activity_note: str = "",
                    parent_task_id: str | None = None,
                    claimed_actor_id: str = "",
                    delegation_note: str = "",
                    owner_agent_id: str = LEGACY_ID,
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
            # Server-confirmed principal from the credential
            # (0.10.34): the agent whose token created the task.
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
            "activity_note": sanitize_text(activity_note),
            "activity_note_at": now if activity_note else None,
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

    def reconcile(self, task_id: str, execution_id: str,
                  action: str, note: str = "") -> dict | None:
        """Confirm (effect happened) or void (did not / superseded)
        a pending execution. Only then may the task complete."""
        if action not in ("confirm", "void"):
            raise HTTPException(400, "action must be confirm or void")
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None:
                return None
            target = next((ex for ex in task.get("executions", [])
                           if ex.get("id") == execution_id), None)
            if target is None:
                raise HTTPException(404, "execution not found")
            target["reconciliation"] = {
                "state": "confirmed" if action == "confirm"
                         else "voided",
                "reason": (target.get("reconciliation") or {})
                          .get("reason", ""),
                "note": sanitize_text(note),
                "resolved_at": _now(),
            }
            if not _pending_recon(task) and \
                    task.get("status") == "needs_reconciliation":
                task["status"] = "active"
            task["updated_at"] = _now()
            task["last_activity_at"] = _now()
            self._save_locked()
            return self._public(task, full=True)

    def update_task(self, task_id: str, *, status: str | None = None,
                    activity_note: str | None = None,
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
                if status == "completed" and _pending_recon(task):
                    raise HTTPException(409, detail={
                        "ok": False,
                        "code": "RECONCILIATION_REQUIRED",
                        "message": "task has executions needing "
                                   "reconciliation",
                        "pending_execution_ids": [
                            ex["id"] for ex in _pending_recon(task)],
                        "instruction": "先核对每条待确认执行：POST "
                            "/protocol/tasks/{id}/reconcile "
                            "{execution_id, action: confirm|void}，"
                            "再完成任务。不要盲目重试原操作。"})
                task["status"] = status
            if activity_note is not None:
                task["activity_note"] = sanitize_text(activity_note)
                task["activity_note_at"] = now
            if title:
                task["title"] = sanitize_text(title, 120)
            task["updated_at"] = now
            task["last_activity_at"] = now
            self._save_locked()
            if task.get("status") in TERMINAL:
                gui_lease.release(reason="task_finished",
                                  task_id=task_id)
            return self._public(task, full=True)

    def _refresh_stale_locked(self, task: dict) -> None:
        if task.get("status") in TERMINAL or task.get("temporary"):
            return
        if task.get("status") in ("stale", "needs_reconciliation",
                                  "offered"):
            return
        if _now() - (task.get("last_activity_at") or 0) \
                > self.stale_seconds:
            task["status"] = "stale"
            self._save_locked()

    # ------------------------------------------------------ executions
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
                         instance_id: str = "") -> dict:
        """Attach an execution; auto-create temp task if unregistered
        (audit mode only — strict rejects before execution).

        ``outcome`` is the execution dimension. The stored result
        keeps transport/execution/verification/task separate."""
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id) if task_id else None
            if task is None:
                created = self.create_task(
                    "未登记操作", temporary=True,
                    owner_agent_id=agent_id or LEGACY_ID)
                task = self._tasks[created["id"]]
            now = _now()
            started = started_at or now
            finished = finished_at or now
            evidence = evidence or {"effect_status": "not_requested"}
            ex = {
                "id": uuid.uuid4().hex[:16],
                "task_id": task["id"],
                "kind": sanitize_text(kind, 40),
                "summary": sanitize_text(summary),
                "outcome": outcome,
                "started_at": started, "finished_at": finished,
                "duration_ms": int(max(0.0, finished - started) * 1000),
                "request_id": request_id,
                "retries": int(retries),
                "evidence": evidence,
                "would_reject": bool(would_reject),
                "rejected_unregistered": bool(rejected_unregistered),
                "agent_id": agent_id or task_owner(task),
                # Log/timeline only (0.10.37): distinguishes
                # instances of one agent; never authorization.
                "instance_id": sanitize_text(instance_id, 64),
            }
            if operation is not None:
                # Intent-lane Operation record (0.10.32): explicit
                # task management, implicit operation registration.
                ex["operation"] = operation
            if recon and _needs_recon(ex):
                ex["reconciliation"] = {"state": "needed",
                                        "reason": _recon_reason(ex)}
            task["executions"].append(ex)
            del task["executions"][:-MAX_EXECUTIONS_PER_TASK]
            task["updated_at"] = now
            task["last_activity_at"] = now
            if _pending_recon(task) and \
                    task["status"] not in ("cancelled", "failed"):
                # Even a completed task reopens: an unconfirmed
                # effect must not hide behind a clean completion.
                task["status"] = "needs_reconciliation"
            elif task["status"] in ("registered", "stale"):
                task["status"] = "active"
            if task.get("temporary") and outcome != "running" and \
                    not _pending_recon(task):
                task["status"] = "completed" if outcome == "done" \
                    else "failed"
            ex["result"] = {
                "transport": transport,
                "execution": outcome,
                "verification": evidence.get("effect_status",
                                             "not_requested"),
                "task": task["status"],
            }
            self._prune_locked()
            self._save_locked()
            return {**ex, "task_title": task["title"]}

    def timeline(self, limit: int = 100) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            rows = []
            for task in self._tasks.values():
                self._refresh_stale_locked(task)
                for ex in task.get("executions", []):
                    rows.append({**ex, "task_title": task["title"],
                                 "task_status": task["status"],
                                 "parent_task_id":
                                     task.get("parent_task_id"),
                                 "depth": int(task.get("depth") or 0),
                                 "claimed_actor_id":
                                     task.get("claimed_actor_id", ""),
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

            totals = {"executions": 0, "rejected_unregistered": 0,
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
            "activity_note": task.get("activity_note", ""),
            "activity_note_at": _iso(task.get("activity_note_at")),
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
        }
        if full:
            out["executions"] = task.get("executions", [])
        return out


store = ProtocolStore()

# ------------------------------------------------------------ routes
router = APIRouter()
AUTH = [Depends(require_token)]


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    activity_note: str = ""
    parent_task_id: str | None = None
    claimed_actor_id: str = ""
    delegation_note: str = ""
    requires_gui: bool = False


class TaskUpdate(BaseModel):
    status: str | None = None
    activity_note: str | None = None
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


def _identity(request: Request):
    from .security import identity_from_request
    identity = identity_from_request(request)
    if identity is None:  # require_token already ran; defensive
        raise HTTPException(401, detail="unauthorized")
    return identity


@router.post("/protocol/tasks", dependencies=AUTH)
def create_task(req: TaskCreate, request: Request):
    """Register a task before working; returns task with id.
    Pass the id as X-FastMesh-Task on write calls. The task is
    owned by the token's agent; other agents can read it but
    cannot advance it (403 TASK_NOT_OWNED). A subtask's parent
    must belong to the same agent (cross-agent delegation is a
    later phase, not an implicit takeover)."""
    identity = _identity(request)
    if req.parent_task_id:
        store.owned_task(req.parent_task_id, identity)
    return {"ok": True, "task": store.create_task(
        req.title, activity_note=req.activity_note,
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


@router.patch("/protocol/tasks/{task_id}", dependencies=AUTH)
@router.post("/protocol/tasks/{task_id}/update", dependencies=AUTH)
def update_task(task_id: str, req: TaskUpdate, request: Request):
    store.owned_task(task_id, _identity(request))
    task = store.update_task(task_id, status=req.status,
                             activity_note=req.activity_note,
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


class ReconcileRequest(BaseModel):
    execution_id: str
    action: str  # confirm | void
    note: str = ""


@router.post("/protocol/tasks/{task_id}/reconcile",
             dependencies=AUTH)
def reconcile_task(task_id: str, req: ReconcileRequest,
                   request: Request):
    """Resolve one needs_reconciliation execution after checking
    reality: confirm = effect happened, void = it did not (or was
    superseded). Task completion is blocked until none pending.
    Owner agent only (panel reconcile is the owner path)."""
    store.owned_task(task_id, _identity(request))
    task = store.reconcile(task_id, req.execution_id, req.action,
                           req.note)
    if task is None:
        raise HTTPException(404, "task not found")
    return {"ok": True, "task": task}


@router.get("/protocol/admission", dependencies=AUTH)
def admission_info():
    """Current write-admission mode (strict/audit)."""
    return {"ok": True, "admission_mode": settings.admission_mode,
            "register": "POST /protocol/tasks {title}, then pass "
                        "X-FastMesh-Task: <id> on writes"}


@router.get("/timeline", dependencies=AUTH)
def timeline(limit: int = 100):
    """Recent executions across tasks, newest first, with
    server-derived stats summary."""
    return {"ok": True, "executions": store.timeline(limit),
            "stats": store.stats()}


@router.get("/protocol/stats", dependencies=AUTH)
def protocol_stats():
    """Trusted server-derived counts (rejected unregistered,
    failed, unconfirmed, screenshots per task). No agent
    self-reported metrics, no scoring."""
    return {"ok": True, "stats": store.stats()}


@router.get("/protocol/tree", dependencies=AUTH)
def protocol_tree(limit: int = 100):
    """Task tree: roots with nested children (subtasks)."""
    return {"ok": True, "roots": store.task_tree(limit)}


@router.get("/agents/me", dependencies=AUTH)
def agent_me(request: Request):
    """Who this token belongs to (identity from credential)."""
    identity = _identity(request)
    return {"ok": True, "agent": identity.public(),
            "gui_lease": gui_lease.current()}


@router.get("/agents", dependencies=AUTH)
def agents_list(request: Request):
    """Registry + presence facts (last request, current task,
    lease holder). No hashes, no fake online state."""
    from .agents import agent_summaries
    return {"ok": True,
            **agent_summaries(tasks=store.list_tasks(100))}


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
# Write endpoints recorded on the timeline. Read-only exempt.
_WRITE_RULES = [
    (re.compile(r"^/gui/(click|type|key|move|scroll|drag|focus|launch|"
                r"sequence|window-action|window-close|"
                r"request-resume)$"), "gui"),
    (re.compile(r"^/gui/element/(click|focus)$"), "gui"),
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
# Exempt by classification (not writes against the desktop/host):
# read-only GETs, /screenshot + /wait (observation), /protocol/*
# (task management itself), /events/ingest (hook scripts with their
# own ingest token — not agent writes; breaking it would kill the
# listener feature, and it cannot act on the machine).

def _query_task(scope) -> str | None:
    qs = scope.get("query_string", b"").decode("utf-8", "replace")
    for pair in qs.split("&"):
        if pair.startswith("task_id="):
            return pair[8:] or None
    return None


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


async def _capability_reject(send, identity, capability, path):
    code = "READONLY_AGENT" if identity.readonly else \
        "CAPABILITY_DENIED"
    body = json.dumps({
        "ok": False, "code": code,
        "message": f"capability not granted: {capability}",
        "capability": capability,
        "agent_id": identity.agent_id, "do_not_retry": True,
        "instruction": "你的身份卡没有勾选这项能力（"
                       f"{capability}），服务端已在执行前拒绝。"
                       "需要开通请主人在面板 Agent 页勾选，"
                       "不要换接口绕过。",
        "result": {"transport": "rejected",
                   "execution": "rejected",
                   "verification": "not_requested",
                   "task": "unregistered"},
    }, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": 403,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length",
                             str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class ProtocolMiddleware:
    """Record write executions; inject task/execution ids into JSON
    responses when the body is small JSON (best-effort, additive)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "")
        path = scope.get("path", "")
        kind = _write_kind(method, path)
        if kind is None:
            cap = capability_for_route(method, path)
            if cap:
                hdrs = {k.decode("latin-1").lower():
                        v.decode("latin-1")
                        for k, v in scope.get("headers", [])}
                client0 = scope["client"][0] \
                    if scope.get("client") else ""
                ident0 = identity_from_headers(
                    hdrs, client_ip=client0)
                if ident0 is not None and (
                        not settings.allowed_ips
                        or client0 in settings.allowed_ips) \
                        and not ident0.has(cap):
                    await _capability_reject(send, ident0, cap, path)
                    return
            # Observation counting for trusted stats: a screenshot
            # carrying a valid task is recorded (kind=screenshot);
            # it stays exempt from admission.
            if path == "/screenshot" and method.upper() == "POST":
                hdrs = {k.decode("latin-1").lower():
                        v.decode("latin-1")
                        for k, v in scope.get("headers", [])}
                tid = hdrs.get("x-fastmesh-task") or _query_task(scope)
                started_s = _now()
                holder = {}
                async def shot_send(message):
                    if message["type"] == "http.response.start":
                        holder["status"] = message["status"]
                    await send(message)
                await self.app(scope, receive, shot_send)
                ident = identity_from_headers(
                        hdrs, client_ip=scope["client"][0]
                        if scope.get("client") else None)
                if tid and store.valid_task(tid) and \
                        holder.get("status", 500) < 400 and ident \
                        and store.task_owner_id(tid) == ident.agent_id:
                    try:
                        store.record_execution(
                            tid, kind="screenshot",
                            summary="POST /screenshot",
                            outcome="done", started_at=started_s,
                            agent_id=ident.agent_id,
                            instance_id=_instance_from_headers(hdrs))
                    except Exception:
                        logger.exception("protocol: record failed")
                return
            await self.app(scope, receive, send)
            return
        headers0 = {k.decode("latin-1").lower():
                    v.decode("latin-1")
                    for k, v in scope.get("headers", [])}
        task_id0 = headers0.get("x-fastmesh-task") or _query_task(scope)
        admitted = store.valid_task(task_id0)
        # Only enforce for authenticated, allowlisted callers;
        # others fall through to the normal 401/403.
        client = scope["client"][0] if scope.get("client") else ""
        identity = identity_from_headers(headers0, client_ip=client)
        authed = identity is not None
        allowlisted = not settings.allowed_ips or \
            client in settings.allowed_ips
        scope = {**scope, "fastmesh_identity": identity}
        cap = capability_for_route(method, path)
        if authed and allowlisted and cap and not identity.has(cap):
            try:
                store.record_execution(
                    None, kind=kind,
                    summary=f"{method} {path} -> rejected "
                            f"(capability {cap} not granted)",
                    outcome="rejected", transport="rejected",
                    agent_id=identity.agent_id, recon=False,
                    instance_id=_instance_from_headers(headers0))
            except Exception:
                logger.exception("protocol: record failed")
            await _capability_reject(send, identity, cap, path)
            return
        if authed and allowlisted and admitted and \
                store.task_owner_id(task_id0) != identity.agent_id:
            # Another agent's task: reject BEFORE execution and
            # record on the caller's own temp task, never mutating
            # the owner's task.
            try:
                store.record_execution(
                    None, kind=kind,
                    summary=f"{method} {path} -> rejected "
                            f"(task owned by another agent)",
                    outcome="rejected", transport="rejected",
                    agent_id=identity.agent_id, recon=False,
                    instance_id=_instance_from_headers(headers0))
            except Exception:
                logger.exception("protocol: record failed")
            owner_id = store.task_owner_id(task_id0)
            body = json.dumps({
                "ok": False, "code": "TASK_NOT_OWNED",
                "message": "task belongs to another agent",
                "owner_agent_id": owner_id,
                "owner_display_name":
                    agent_store.display_name(owner_id),
                "task_id": task_id0, "do_not_retry": True,
                "instruction": "这个任务属于别的 Agent，你只能读"
                               "不能推进。登记自己的任务，或请"
                               "主人处理；不要重试写这个任务。",
                "result": {"transport": "rejected",
                           "execution": "rejected",
                           "verification": "not_requested",
                           "task": "not_owned"},
            }, ensure_ascii=False).encode()
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type",
                                     b"application/json"),
                                    (b"content-length",
                                     str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        if authed and allowlisted and not admitted:
            if settings.admission_mode == "strict":
                try:
                    store.record_execution(
                        None, kind=kind,
                        summary=f"{method} {path} -> rejected "
                                f"(no registered task)",
                        outcome="rejected", transport="rejected",
                        rejected_unregistered=True,
                        agent_id=identity.agent_id,
                        instance_id=_instance_from_headers(headers0))
                except Exception:
                    logger.exception("protocol: record failed")
                body = json.dumps({
                    "ok": False, "code": "TASK_NOT_REGISTERED",
                    "message": "write rejected: no valid registered "
                               "protocol task",
                    "instruction": "先登记任务：POST /protocol/tasks "
                        "{title} 拿到 id，写操作带请求头 "
                        "X-FastMesh-Task: <id>；任务完成/取消后"
                        "不能再用，重新登记。只读操作不需要任务。",
                    "result": {"transport": "rejected",
                               "execution": "rejected",
                               "verification": "not_requested",
                               "task": "unregistered"},
                }, ensure_ascii=False).encode()
                await send({"type": "http.response.start",
                            "status": 428,
                            "headers": [(b"content-type",
                                         b"application/json"),
                                        (b"content-length",
                                         str(len(body)).encode())]})
                await send({"type": "http.response.body",
                            "body": body})
                return
            scope = {**scope,
                     "fastmesh_would_reject": True}
        if path == "/exec/stream":
            # NDJSON stream: never buffer; record on completion.
            started_s = _now()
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
            hdrs = {k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in scope.get("headers", [])}
            st = holder.get("status", 500)
            if st not in (401, 403) and not holder.get("dedup"):
                m = re.search(rb'"type":\s*"exit"[^}]*"status":'
                              rb'\s*"(\w+)"', holder["tail"])
                if st >= 400:
                    outcome = _execution_outcome(st, None)
                elif m:
                    outcome = m.group(1).decode()
                else:
                    # Stream ended before exit (disconnect/resume):
                    # command may still run — say running, not done.
                    outcome = "running"
                try:
                    store.record_execution(
                        hdrs.get("x-fastmesh-task")
                        or _query_task(scope),
                        kind="exec",
                        summary=f"POST /exec/stream -> {st} {outcome}",
                        outcome=outcome, started_at=started_s,
                        would_reject=bool(
                            scope.get("fastmesh_would_reject")),
                        agent_id=(scope.get("fastmesh_identity")
                                  .agent_id if scope.get(
                                      "fastmesh_identity")
                                  else None),
                        instance_id=_instance_from_headers(hdrs))
                except Exception:
                    logger.exception("protocol: record failed")
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        task_id = headers.get("x-fastmesh-task") or _query_task(scope)
        started = _now()
        status_holder: dict = {}
        body_parts: list[bytes] = []
        buffered = {"on": True}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                status_holder["headers"] = message.get("headers", [])
                # Hold the start message until we know whether we
                # can append protocol ids to a small JSON body.
                return
            if message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if buffered["on"]:
                    body_parts.append(chunk)
                    if sum(len(p) for p in body_parts) > 262144:
                        buffered["on"] = False
                        await _flush(send, status_holder, body_parts)
                        body_parts.clear()
                    elif not message.get("more_body"):
                        await self._finish(send, scope, kind, task_id,
                                           started, status_holder,
                                           b"".join(body_parts))
                    return
                await send(message)
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)
        if buffered["on"] and "status" in status_holder \
                and not body_parts:
            await self._finish(send, scope, kind, task_id, started,
                               status_holder, b"")

    async def _finish(self, send, scope, kind, task_id, started,
                      status_holder, body: bytes):
        status = status_holder.get("status", 500)
        payload = None
        try:
            payload = json.loads(body) if body else None
        except Exception:
            payload = None
        deduplicated = isinstance(payload, dict) and \
            payload.get("deduplicated")
        # Idempotency dedup first: a repeated request_id is not a
        # new execution and must not spawn a temp task.
        if not deduplicated and status not in (401, 403):
            outcome = _execution_outcome(status, payload)
            evidence = None
            if isinstance(payload, dict) and \
                    isinstance(payload.get("evidence"), dict):
                evidence = payload["evidence"]
            request_id = payload.get("request_id") \
                if isinstance(payload, dict) else None
            try:
                ex = store.record_execution(
                    task_id, kind=kind,
                    summary=f"{scope.get('method')} {scope.get('path')}"
                            f" -> {status} {outcome}",
                    outcome=outcome, started_at=started,
                    request_id=request_id, evidence=evidence,
                    would_reject=bool(
                        scope.get("fastmesh_would_reject")),
                    agent_id=(scope.get("fastmesh_identity").agent_id
                              if scope.get("fastmesh_identity")
                              else None),
                    instance_id=_instance_from_headers(
                        {k.decode("latin-1").lower():
                         v.decode("latin-1")
                         for k, v in scope.get("headers", [])}))
                if isinstance(payload, dict):
                    payload = {**payload,
                               "protocol_task_id": ex["task_id"],
                               "execution_id": ex["id"],
                               "result": ex["result"]}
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

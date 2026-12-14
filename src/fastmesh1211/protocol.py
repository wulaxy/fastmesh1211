"""Operation protocol: Task / Execution / Evidence timeline (0.10.29).

Foundation layer below MCP/skills. HTTP stays stateless — no
Session, no heartbeat, no fake "connected". What the PC can prove
is recorded: a Task the owner asked for, Executions the host ran,
Evidence observed afterwards. Agent self-reported activity is a
timestamped hint only; the authoritative display never claims
"thinking" or "stuck".

Routes live under /protocol/* because /tasks/{id} already belongs
to exec jobs. Write operations accept ``X-FastMesh-Task: <id>``
header (preferred) or ``task_id`` in JSON body/query. A write
without one auto-creates a one-shot "未登记操作" task so the
timeline has a floor of transparency; temp tasks are never merged
across calls, and request_id deduplication happens before any
temp task would be created for a repeated call (the recording
middleware skips deduplicated responses).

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

from .core import logger, settings
from .security import require_token

TASK_STATUSES = ("registered", "active", "waiting_user", "stale",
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


class ProtocolStore:
    def __init__(self, data_dir=None, stale_seconds: float | None = None):
        self._dir = data_dir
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
            if task.get("status") not in TERMINAL:
                # Service restarted: we cannot prove the agent is
                # still on it. Stale, not offline, not failed.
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
                    activity_note: str = "") -> dict:
        now = _now()
        task = {
            "id": uuid.uuid4().hex[:16],
            "title": sanitize_text(title, 120) or "未命名任务",
            "status": "registered",
            "temporary": temporary,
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

    def update_task(self, task_id: str, *, status: str | None = None,
                    activity_note: str | None = None,
                    title: str | None = None) -> dict | None:
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id)
            if task is None:
                return None
            now = _now()
            if status is not None:
                if status not in TASK_STATUSES:
                    raise HTTPException(
                        400, f"status must be one of {TASK_STATUSES}")
                task["status"] = status
            if activity_note is not None:
                task["activity_note"] = sanitize_text(activity_note)
                task["activity_note_at"] = now
            if title:
                task["title"] = sanitize_text(title, 120)
            task["updated_at"] = now
            task["last_activity_at"] = now
            self._save_locked()
            return self._public(task, full=True)

    def _refresh_stale_locked(self, task: dict) -> None:
        if task.get("status") in TERMINAL or task.get("temporary"):
            return
        if task.get("status") == "stale":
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
                         evidence: dict | None = None) -> dict:
        """Attach an execution; auto-create temp task if unregistered."""
        with self._lock:
            self._ensure_loaded()
            task = self._tasks.get(task_id) if task_id else None
            if task is None:
                created = self.create_task("未登记操作", temporary=True)
                task = self._tasks[created["id"]]
            now = _now()
            started = started_at or now
            finished = finished_at or now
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
                "evidence": evidence or {
                    "effect_status": "not_requested"},
            }
            task["executions"].append(ex)
            del task["executions"][:-MAX_EXECUTIONS_PER_TASK]
            task["updated_at"] = now
            task["last_activity_at"] = now
            if task["status"] in ("registered", "stale"):
                task["status"] = "active"
            if task.get("temporary") and outcome != "running":
                task["status"] = "completed" if outcome == "done" \
                    else "failed"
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
                                 "task_status": task["status"]})
            rows.sort(key=lambda r: r.get("started_at") or 0,
                      reverse=True)
            return rows[:max(1, min(500, limit))]

    def active_task(self) -> dict | None:
        """Most recently active non-terminal task, for the bubble."""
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
            task = max(candidates,
                       key=lambda t: t.get("updated_at") or 0)
            return self._public(task, full=True)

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


class TaskUpdate(BaseModel):
    status: str | None = None
    activity_note: str | None = None
    title: str | None = None


@router.post("/protocol/tasks", dependencies=AUTH)
def create_task(req: TaskCreate):
    """Register a task before working; returns task with id.
    Pass the id as X-FastMesh-Task on write calls."""
    return {"ok": True, "task": store.create_task(
        req.title, activity_note=req.activity_note)}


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
def update_task(task_id: str, req: TaskUpdate):
    task = store.update_task(task_id, status=req.status,
                             activity_note=req.activity_note,
                             title=req.title)
    if task is None:
        raise HTTPException(404, "task not found")
    return {"ok": True, "task": task}


@router.post("/protocol/tasks/{task_id}/complete", dependencies=AUTH)
def complete_task(task_id: str):
    return update_task(task_id, TaskUpdate(status="completed"))


@router.post("/protocol/tasks/{task_id}/cancel", dependencies=AUTH)
def cancel_task(task_id: str):
    return update_task(task_id, TaskUpdate(status="cancelled"))


@router.get("/timeline", dependencies=AUTH)
def timeline(limit: int = 100):
    """Recent executions across tasks, newest first."""
    return {"ok": True, "executions": store.timeline(limit)}


# ------------------------------------------------- recording middleware
# Write endpoints recorded on the timeline. Read-only exempt.
_WRITE_RULES = [
    (re.compile(r"^/gui/(click|type|key|move|scroll|drag|focus|launch|"
                r"sequence|window-action|window-close)$"), "gui"),
    (re.compile(r"^/gui/element/(click|focus)$"), "gui"),
    (re.compile(r"^/gui/clipboard$"), "gui"),
    (re.compile(r"^/exec(/stream)?$"), "exec"),
    (re.compile(r"^/files/(upload-raw|upload-archive|text-write)$"),
     "file"),
    (re.compile(r"^/files/upload-session/[^/]+/complete$"), "file"),
    (re.compile(r"^/system/process-kill$"), "process"),
]


def _write_kind(method: str, path: str) -> str | None:
    if method.upper() not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    if path == "/gui/clipboard" and method.upper() != "POST":
        return None
    for pattern, kind in _WRITE_RULES:
        if pattern.match(path):
            return kind
    return None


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
            await self.app(scope, receive, send)
            return
        if path == "/exec/stream":
            # NDJSON stream: never buffer; record on completion.
            started_s = _now()
            holder: dict = {}
            async def stream_send(message):
                if message["type"] == "http.response.start":
                    holder["status"] = message["status"]
                await send(message)
            await self.app(scope, receive, stream_send)
            hdrs = {k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in scope.get("headers", [])}
            st = holder.get("status", 500)
            if st not in (401, 403):
                try:
                    store.record_execution(
                        hdrs.get("x-fastmesh-task") or None,
                        kind="exec", summary="POST /exec/stream -> %d" % st,
                        outcome="done" if st < 400 else "failed",
                        started_at=started_s)
                except Exception:
                    logger.exception("protocol: record failed")
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers", [])}
        task_id = headers.get("x-fastmesh-task") or None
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
            outcome = "done" if status < 400 else "failed"
            if isinstance(payload, dict) and \
                    payload.get("status") in ("interrupted", "unknown"):
                outcome = payload["status"]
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
                            f" -> {status}",
                    outcome=outcome, started_at=started,
                    request_id=request_id, evidence=evidence)
                if isinstance(payload, dict):
                    payload = {**payload,
                               "protocol_task_id": ex["task_id"],
                               "execution_id": ex["id"]}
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

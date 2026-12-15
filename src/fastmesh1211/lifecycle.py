"""GUI operation lifecycle: serial scheduler + request_id registry.

Two determinism gaps closed in 0.10.28 (incremental, reusing the
exec task registry's semantics rather than a new framework):

1. **Serial GUI scheduler.**  Concurrent GUI-mutating requests used
   to interleave freely (two sequences, or a click landing mid-drag
   from another request).  ``gui_serial`` is a FastAPI yield
   dependency: one GUI mutation runs at a time, others queue up to
   ``GUI_QUEUE_WAIT`` seconds and then get ``409 GUI_BUSY`` instead
   of silently interleaving.  The takeover gate runs *after* the
   lock is acquired, so a request queued while the user grabs the
   mouse still gets its 423 instead of acting.

2. **request_id idempotency for sequence/launch.**  Same id + same
   payload returns the original record's status/result and never
   re-executes; same id + different payload is a 409.  GUI actions
   cannot be exactly-once, so the record is honest about it:
   ``running`` while executing, ``done``/``failed``/``interrupted``
   (takeover stopped it part-way, results say how far it got), and
   ``unknown`` when the service died mid-operation (a record found
   still ``running`` at startup — the action may or may not have
   happened; re-screenshot before deciding).  Records persist to
   ``<data_dir>/gui-ops.json`` (newest 500) so dedupe and the
   unknown state survive restarts.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, Request

from .agents import gui_lease
from .core import logger, settings

GUI_QUEUE_WAIT = 60.0
MAX_GUI_OPS = 500
OP_TTL_SECONDS = 24 * 3600  # request_id dedupe window
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")

_gui_lock = threading.Lock()
_gui_holder: dict = {"task_id": None}
def fencing_still_valid() -> bool:
    """Fencing token of the GUI write now executing lives in
    _gui_holder (the serial lock guarantees one at a time; a
    ContextVar would break across FastAPI's dependency/endpoint
    contexts). Long ops (sequence) re-check per step so a
    force-release mid-op stops remaining input."""
    agent_id = _gui_holder.get("agent_id")
    epoch = _gui_holder.get("lease_epoch")
    if not agent_id or epoch is None:
        return True
    return gui_lease.validate(
        agent_id, epoch, _gui_holder.get("instance_id") or "")


def _request_identity(request):
    if request is None:
        return None
    identity = getattr(getattr(request, "state", None),
                       "fastmesh_identity", None)
    if identity is not None:
        return identity
    # Intent lanes pass a SimpleNamespace with headers only.
    from .security import identity_from_headers
    client = getattr(request, "client", None)
    return identity_from_headers(
        request.headers,
        client_ip=client.host if client else None)


def gui_busy_error(holder_lease: dict | None,
                   holder_task_id=None, task_id=None):
    lease = holder_lease or {}
    holder_name = lease.get("holder_display_name") or "另一个 Agent"
    return HTTPException(status_code=409, detail={
        "ok": False,
        "code": "GUI_BUSY",
        "conflict_kind": "other_agent",
        "holder": lease.get("holder_agent_id") or "other_task",
        "holder_agent_id": lease.get("holder_agent_id"),
        "holder_display_name": lease.get("holder_display_name"),
        "holder_task_id": holder_task_id
        or lease.get("holder_task_id"),
        "holder_task_title": lease.get("holder_task_title", ""),
        "holder_instance_id": lease.get("holder_instance_id", ""),
        "holder_last_activity_at":
            lease.get("last_activity_at"),
        "lease_epoch": lease.get("lease_epoch"),
        "held_seconds": lease.get("held_seconds"),
        "idle_seconds": lease.get("idle_seconds"),
        "same_task": bool(holder_task_id and task_id
                          and holder_task_id == task_id),
        "do_not_retry": True,
        "message": f"{holder_name} holds the GUI lease",
        "instruction": f"{holder_name} 正在操作桌面（GUI 租约），"
            "不是主人接管（主人接管是 423）。不要循环重试：先做"
            "非 GUI 的部分，或等几秒后 GET /snapshot 重新观察；"
            "租约空闲 5 分钟自动释放。",
        "wait_endpoint": "/snapshot",
    })


def gui_serial(request: Request = None):
    """Yield dependency: GUI lease arbitration + serial execution.

    Lease: first GUI write implicitly acquires it for that
    actor+instance (0.10.38, not Task-bound); another agent or
    instance gets 409 GUI_BUSY + holder facts, never queued or
    interleaved. Owner takeover (423) revokes; idle 5 min
    auto-releases; after losing it, re-observe — never reuse
    old coordinates."""
    task_id = None
    lease_epoch = None
    instance_id = ""
    if request is not None:
        task_id = request.headers.get("x-fastmesh-task")
        instance_id = request.headers.get(
            "x-fastmesh-instance-id") or ""
    identity = _request_identity(request)
    if identity is not None:
        task_title = ""
        if task_id:
            try:
                from .protocol import store as _pstore
                task = _pstore.get_task(task_id)
                task_title = (task or {}).get("title", "")
            except Exception:
                task_title = ""
        granted, holder = gui_lease.acquire(
            identity, task_id, task_title,
            instance_id=instance_id)
        if not granted:
            raise gui_busy_error(holder, task_id=task_id)
        lease_epoch = (holder or {}).get("lease_epoch")
    acquired = _gui_lock.acquire(timeout=GUI_QUEUE_WAIT)
    if not acquired:
        raise gui_busy_error(gui_lease.current(),
                             holder_task_id=_gui_holder.get("task_id"),
                             task_id=task_id)
    # Fencing re-check after queueing (0.10.37): the lease may
    # have expired / been force-released / taken by another
    # agent while this request waited for the serial lock. The
    # old holder's write is rejected, never interleaved.
    if identity is not None and not gui_lease.validate(
            identity.agent_id, lease_epoch, instance_id):
        _gui_lock.release()
        raise gui_busy_error(gui_lease.current(), task_id=task_id)
    _gui_holder["task_id"] = task_id
    _gui_holder["agent_id"] = identity.agent_id if identity else None
    _gui_holder["lease_epoch"] = lease_epoch
    _gui_holder["instance_id"] = instance_id
    try:
        yield
    finally:
        _gui_holder["task_id"] = None
        _gui_holder["agent_id"] = None
        _gui_holder["lease_epoch"] = None
        _gui_holder["instance_id"] = None
        if identity is not None:
            # Renewal only from this real GUI write, same epoch.
            gui_lease.touch_activity(identity.agent_id, lease_epoch,
                                     instance_id)
        _gui_lock.release()


def _expired(record: dict) -> bool:
    try:
        created = datetime.fromisoformat(record.get("created_at") or "")
    except Exception:
        return False
    return (datetime.now(UTC) - created).total_seconds() \
        > OP_TTL_SECONDS


def payload_hash(kind: str, payload: dict) -> str:
    canonical = json.dumps({"kind": kind, **payload},
                           ensure_ascii=False, sort_keys=True,
                           default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_request_id(request_id: str | None) -> None:
    if request_id is not None and not _REQUEST_ID_RE.match(request_id):
        raise HTTPException(
            status_code=400,
            detail="request_id must be 1-128 chars of [A-Za-z0-9_.-] "
                   "starting alphanumeric")


class GuiOpRegistry:
    """request_id -> GUI operation record, persisted as one JSON file."""

    def __init__(self, data_dir=None):
        self._dir = data_dir
        self._lock = threading.Lock()
        self._ops: dict[str, dict] = {}
        self._loaded = False

    @property
    def _path(self):
        base = self._dir if self._dir is not None else settings.data_dir
        return base / "gui-ops.json"

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        for request_id, record in raw.items():
            if not isinstance(record, dict):
                continue
            if record.get("status") == "running":
                # Service died mid-operation: the clicks may or may
                # not have landed.  Say so, never claim success.
                record = {**record, "status": "unknown",
                          "error": "service restarted while the "
                                   "operation was running; outcome "
                                   "unknown — re-screenshot to verify"}
            self._ops[request_id] = record

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._ops, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(self._path)
        except Exception:
            logger.exception("gui-ops: failed to persist registry")

    def begin(self, kind: str, request_id: str | None,
              payload: dict) -> tuple[dict | None, bool]:
        """(record, created).  No request_id -> (None, True): run
        untracked, historical behaviour.  Existing id+payload ->
        (record, False): do not re-execute.  Id reused with a
        different payload/kind -> 409."""
        validate_request_id(request_id)
        if not request_id:
            return None, True
        digest = payload_hash(kind, payload)
        with self._lock:
            self._ensure_loaded()
            existing = self._ops.get(request_id)
            if existing is not None and _expired(existing):
                # TTL elapsed: the id may be reused as a new op.
                self._ops.pop(request_id, None)
                existing = None
            if existing is not None:
                if existing.get("payload_hash") != digest:
                    raise HTTPException(status_code=409, detail={
                        "ok": False,
                        "code": "REQUEST_ID_CONFLICT",
                        "message": "request_id already used with a "
                                   "different payload",
                        "instruction": "换一个 request_id，或用完全相同"
                                       "的请求重试以拿到原操作结果。",
                        "request_id": request_id,
                    })
                return dict(existing), False
            record = {
                "op_id": uuid.uuid4().hex[:16],
                "kind": kind,
                "request_id": request_id,
                "payload_hash": digest,
                "status": "running",
                "result": None,
                "error": None,
                "created_at": datetime.now(UTC).isoformat(),
                "finished_at": None,
            }
            self._ops[request_id] = record
            if len(self._ops) > MAX_GUI_OPS:
                finished = sorted(
                    (r for r in self._ops.values()
                     if r.get("status") != "running"),
                    key=lambda r: r.get("created_at") or "")
                for old in finished[:len(self._ops) - MAX_GUI_OPS]:
                    self._ops.pop(old["request_id"], None)
            self._save_locked()
            return dict(record), True

    def finish(self, request_id: str | None, status: str,
               result: dict | None = None,
               error: str | None = None) -> None:
        if not request_id:
            return
        with self._lock:
            self._ensure_loaded()
            record = self._ops.get(request_id)
            if record is None:
                return
            record["status"] = status
            record["result"] = result
            record["error"] = error
            record["finished_at"] = datetime.now(UTC).isoformat()
            self._save_locked()


registry = GuiOpRegistry()


def deduped_response(record: dict) -> dict:
    """Response for a repeated request_id: original outcome, honest
    status, never a re-execution."""
    out = {
        "ok": record.get("status") == "done",
        "deduplicated": True,
        "op_id": record.get("op_id"),
        "kind": record.get("kind"),
        "request_id": record.get("request_id"),
        "status": record.get("status"),
    }
    if record.get("result") is not None:
        out["result"] = record["result"]
    if record.get("error"):
        out["error"] = record["error"]
    if record.get("status") == "unknown":
        out["instruction"] = ("上次执行结果未知（服务中途重启），先截图"
                              "确认界面状态再决定是否换 request_id 重做。")
    return out


def run_idempotent(kind: str, request_id: str | None, payload: dict,
                   fn) -> dict:
    """Run fn once per request_id (24h TTL); retries return the
    original outcome with deduplicated=true and never re-execute.
    Same id + different payload is a 409. Used by click/type/
    text-write; sequence/launch keep their inline variants."""
    record, created = registry.begin(kind, request_id, payload)
    if not created:
        return deduped_response(record)
    try:
        result = fn()
    except HTTPException as exc:
        registry.finish(request_id, "failed",
                        error=str(exc.detail)[:300])
        raise
    except Exception as exc:
        registry.finish(request_id, "failed", error=str(exc)[:300])
        raise
    registry.finish(request_id, "done", result=result)
    if request_id:
        result = {**result, "request_id": request_id,
                  "deduplicated": False, "status": "done"}
    return result

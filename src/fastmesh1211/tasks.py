"""Background task execution and persistence.

Idempotency (0.10.27): ``POST /exec`` and ``POST /exec/stream``
accept an optional ``request_id``.  Repeating a request with the
same id and the same payload returns the existing task instead of
executing again (safe retry over a flaky tunnel); the same id with
a different payload is a 409.  Streamed output is recorded as a
per-task event log with sequence numbers, so a disconnected stream
can resume from the last seen ``seq`` (``after_seq`` on
``/exec/stream``, or ``GET /tasks/{id}/events``) without missing or
duplicating lines.  A stream started *with* a request_id keeps
running after disconnect precisely so it can be resumed; without
one, disconnect still kills the process tree (historical
behaviour: never leave a command running unattended by accident).
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import subprocess
import threading
import time
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field, model_validator

from .activity import EXEC
from .activity import manager as activity
from .core import atomic_tmp, logger, psutil, settings
from .security import redact_args, require_auth
from .util import decode_bytes, line_count, truncate

router = APIRouter()

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
# Retention aligns with the persisted-task load window: the newest
# 500 tasks are kept in memory (and therefore dedupe-able); older
# finished tasks are evicted from memory, files stay on disk.
MAX_TASKS_IN_MEMORY = 500
MAX_EVENTS_PER_TASK = 50000
MAX_EVENT_BYTES_PER_TASK = 4 * 1024 * 1024
MAX_OUTPUT_BYTES_PER_TASK = 8 * 1024 * 1024
_FINISHED = ("done", "failed", "detached")


def _exec_creation_flags():
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return flags


def _hidden_startupinfo():
    if os.name != "nt":
        return None
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = subprocess.SW_HIDE
    return si


class ExecRequest(BaseModel):
    program: str | None = None
    # Agent-natural alias (0.10.48): command="echo hi" runs via
    # PowerShell on Windows / sh elsewhere, instead of a 422
    # round trip teaching the caller the program/args shape.
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    timeout: int | None = 300
    detached: bool = False
    # Idempotency key: same id + same payload = same task, never
    # re-executed.  wait_seconds is response shaping only and is
    # deliberately not part of the payload identity.
    request_id: str | None = None
    wait_seconds: float = 0.0

    @model_validator(mode="after")
    def _normalize_command(self):
        if self.command and not self.program:
            if os.name == "nt":
                self.program = "powershell"
                self.args = ["-NoProfile", "-Command", self.command]
            else:
                self.program = "sh"
                self.args = ["-c", self.command]
        if not self.program:
            raise ValueError("program or command is required")
        return self


def _payload_hash(req: ExecRequest) -> str:
    canonical = json.dumps({
        "program": req.program,
        "args": req.args,
        "cwd": req.cwd,
        "timeout": req.timeout or 300,
        "detached": bool(req.detached),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_request_id(request_id: str | None) -> None:
    if request_id is not None and not _REQUEST_ID_RE.match(request_id):
        raise HTTPException(
            status_code=400,
            detail="request_id must be 1-128 chars of [A-Za-z0-9_.-] "
                   "starting alphanumeric")


class TaskInfo:
    def __init__(self, task_id, program, args, cwd, timeout,
                 request_id=None, payload_hash=None):
        self.task_id = task_id
        self.program = program
        self.args = args
        self.cwd = cwd
        self.timeout = timeout
        self.status = "queued"
        self.returncode = None
        self.stdout = ""
        self.stderr = ""
        self.error = None
        self.created_at = datetime.now(UTC).isoformat()
        self.finished_at = None
        self.pid = None
        self.detached = False
        self.request_id = request_id
        self.payload_hash = payload_hash
        # Sequenced event log (stream output + start/exit), the
        # resume substrate.  _cond wakes event waiters/subscribers.
        self.events: list[dict] = []
        self._next_seq = 1
        self._cond = threading.Condition()
        self.done_event = threading.Event()
        self._proc = None
        self.client_disconnected = False
        self.started_mono = None
        self.last_activity_mono = None
        self.last_activity_at = None

    @property
    def latest_seq(self) -> int:
        with self._cond:
            return self._next_seq - 1

    def record_event(self, kind: str, **fields) -> dict:
        with self._cond:
            event = {"seq": self._next_seq, "type": kind,
                     "ts": datetime.now(UTC).isoformat(),
                     "task_id": self.task_id, **fields}
            self._next_seq += 1
            self.events.append(event)
            if len(self.events) > MAX_EVENTS_PER_TASK:
                del self.events[:len(self.events) - MAX_EVENTS_PER_TASK]
            self._cond.notify_all()
        try:
            path = settings.tasks_dir / f"{self.task_id}.events.jsonl"
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            if path.stat().st_size > MAX_EVENT_BYTES_PER_TASK:
                lines = path.read_text(
                    encoding="utf-8", errors="replace").splitlines()
                tail, size = [], 0
                for line in reversed(lines):
                    need = len(line.encode("utf-8")) + 1
                    if (len(tail) >= MAX_EVENTS_PER_TASK // 2
                            or size + need > MAX_EVENT_BYTES_PER_TASK // 2):
                        break
                    tail.append(line)
                    size += need
                tail.reverse()
                tmp = atomic_tmp(path)
                tmp.write_text("".join(l + "\n" for l in tail),
                               encoding="utf-8")
                tmp.replace(path)
        except Exception:
            pass
        return event

    def events_after(self, after_seq: int, limit: int = 1000) -> list[dict]:
        with self._cond:
            return [e for e in self.events if e["seq"] > after_seq][:limit]

    def wait_events(self, after_seq: int, timeout: float) -> list[dict]:
        """Block until an event past after_seq exists, the task
        finishes, or timeout elapses; return what's available."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while True:
                ready = [e for e in self.events if e["seq"] > after_seq]
                # done_event, not status: status flips just before
                # the exit event is recorded, and a waiter must not
                # return a tail that is missing that exit.
                if ready or self.done_event.is_set():
                    return ready
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._cond.wait(timeout=remaining)

    def mark_finished(self) -> None:
        with self._cond:
            self._cond.notify_all()
        self.done_event.set()

    def output_file(self, stream: str):
        return settings.tasks_dir / f"{self.task_id}.{stream}.txt"

    def progress(self, tails: bool = True) -> dict:
        now = time.monotonic()
        started = self.started_mono
        last = self.last_activity_mono or started
        running = self.status in ("queued", "running")
        idle = round(now - last, 1) if (running and last) else None
        return {
            "elapsed_seconds": round(now - started, 1) if started else None,
            "last_activity_at": self.last_activity_at,
            "last_activity_age_seconds": idle,
            "output_bytes": len(self.stdout.encode()) + len(self.stderr.encode()),
            # Tails only where they are the point (running-task
            # progress); finished responses carry stdout/stderr
            # themselves, repeating tails there is pure duplication.
            **({"stdout_tail": self.stdout[-500:],
                "stderr_tail": self.stderr[-500:]} if tails else {}),
            # No output for 60s while running: probably stuck or
            # waiting on something invisible; say so, don't guess.
            "stuck_suspected": bool(running and idle is not None and idle > 60),
            "poll_hint": (f"GET /tasks/{self.task_id}?wait=30 or GET /progress"
                          if running else None),
        }

    def to_dict(self):
        out, out_trunc = truncate(self.stdout)
        err, err_trunc = truncate(self.stderr)
        return {
            "task_id": self.task_id,
            "status": self.status,
            "returncode": self.returncode,
            "program": self.program,
            "args": self.args,
            "cwd": self.cwd,
            "stdout": out,
            "stderr": err,
            "stdout_truncated": out_trunc,
            "stderr_truncated": err_trunc,
            # Inline output is head+tail ~2KB each; totals + the
            # full-output files (also GET /tasks/{id}/output).
            "stdout_lines": line_count(self.stdout),
            "stderr_lines": line_count(self.stderr),
            "stdout_file": str(self.output_file("stdout")),
            "stderr_file": str(self.output_file("stderr")),
            "error": self.error,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "pid": self.pid,
            "detached": self.detached,
            "request_id": self.request_id,
            "latest_seq": self.latest_seq,
            "progress": self.progress(tails=False),
        }

    def save(self):
        try:
            d = self.to_dict()
            d["stdout"] = self.stdout
            d["stderr"] = self.stderr
            d["payload_hash"] = self.payload_hash
            tmp = atomic_tmp(settings.tasks_dir / f"{self.task_id}.json")
            tmp.write_text(json.dumps(d, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(settings.tasks_dir / f"{self.task_id}.json")
        except Exception:
            pass


TASKS: dict[str, TaskInfo] = {}
REQUEST_INDEX: dict[str, str] = {}
TASKS_LOCK = threading.Lock()


def _delete_task_files(task_id: str) -> None:
    """Remove disk artifacts of an evicted task (never touch live
    tasks or the caller's data outside tasks_dir)."""
    base = settings.tasks_dir
    for suffix in (".json", ".events.jsonl", ".stdout.txt",
                   ".stderr.txt", ""):
        path = base / f"{task_id}{suffix}"
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _prune_tasks_locked() -> None:
    """Evict oldest finished tasks beyond the retention window and
    delete their disk artifacts. Caller holds TASKS_LOCK."""
    if len(TASKS) <= MAX_TASKS_IN_MEMORY:
        return
    finished = sorted(
        (t for t in TASKS.values() if t.status in _FINISHED),
        key=lambda t: t.created_at)
    excess = len(TASKS) - MAX_TASKS_IN_MEMORY
    for task in finished[:excess]:
        TASKS.pop(task.task_id, None)
        if task.request_id and \
                REQUEST_INDEX.get(task.request_id) == task.task_id:
            REQUEST_INDEX.pop(task.request_id, None)
        _delete_task_files(task.task_id)


def _load_persisted_tasks():
    try:
        files = sorted(settings.tasks_dir.glob("*.json"),
                       key=lambda x: (x.stat().st_mtime_ns,
                                      x.stat().st_size))[-MAX_TASKS_IN_MEMORY:]
    except Exception:
        return
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            t = TaskInfo(d["task_id"], d.get("program", ""),
                         d.get("args") or [], d.get("cwd"), 300,
                         request_id=d.get("request_id"),
                         payload_hash=d.get("payload_hash"))
            t.status = d.get("status", "failed")
            t.returncode = d.get("returncode")
            t.stdout = d.get("stdout") or ""
            t.stderr = d.get("stderr") or ""
            t.error = d.get("error")
            t.created_at = d.get("created_at") or t.created_at
            t.finished_at = d.get("finished_at")
            t.pid = d.get("pid")
            t.detached = bool(d.get("detached"))
            # Reload the event log so stream resume (and dedupe)
            # survive a service restart.
            events_file = settings.tasks_dir / f"{t.task_id}.events.jsonl"
            if events_file.is_file():
                lines = events_file.read_text(
                    encoding="utf-8", errors="replace").splitlines()
                for line in lines[-MAX_EVENTS_PER_TASK:]:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and \
                            isinstance(event.get("seq"), int):
                        t.events.append(event)
                        t._next_seq = max(t._next_seq, event["seq"] + 1)
            if t.status in ("queued", "running"):
                t.status = "failed"
                t.error = "interrupted by service restart"
                t.finished_at = datetime.now(UTC).isoformat()
                t.save()
                if not t.events or t.events[-1].get("type") != "exit":
                    t.record_event("exit", returncode=None,
                                   status="failed", error=t.error)
            if t.status in _FINISHED:
                t.done_event.set()
            TASKS[t.task_id] = t
            if t.request_id:
                REQUEST_INDEX[t.request_id] = t.task_id
        except Exception:
            continue


_load_persisted_tasks()


def _create_or_dedupe(req: ExecRequest) -> tuple[TaskInfo, bool]:
    """(task, created).  Same request_id + same payload returns the
    existing task; same id + different payload is a 409."""
    _validate_request_id(req.request_id)
    payload_hash = _payload_hash(req)
    with TASKS_LOCK:
        if req.request_id:
            existing_id = REQUEST_INDEX.get(req.request_id)
            existing = TASKS.get(existing_id) if existing_id else None
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise HTTPException(status_code=409, detail={
                        "ok": False,
                        "code": "REQUEST_ID_CONFLICT",
                        "message": "request_id already used with a "
                                   "different payload",
                        "instruction": "换一个 request_id，或用完全相同"
                                       "的请求重试以拿到原任务结果。",
                        "request_id": req.request_id,
                        "task_id": existing.task_id,
                    })
                return existing, False
        task_id = uuid.uuid4().hex[:16]
        task = TaskInfo(task_id, req.program, req.args, req.cwd,
                        req.timeout or 300,
                        request_id=req.request_id,
                        payload_hash=payload_hash)
        task.detached = bool(req.detached)
        TASKS[task_id] = task
        if req.request_id:
            REQUEST_INDEX[req.request_id] = task_id
        _prune_tasks_locked()
    task.save()
    return task, True


def _kill_tree(proc):
    try:
        if psutil is not None:
            try:
                parent = psutil.Process(proc.pid)
                children = parent.children(recursive=True)
            except Exception:
                children = []
            for c in children:
                try:
                    c.kill()
                except Exception:
                    pass
            try:
                parent.kill()
            except Exception:
                pass
            try:
                psutil.wait_procs(children + [parent], timeout=3)
            except Exception:
                pass
            return
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _finalize_task(task: TaskInfo) -> None:
    if task.status != "detached":
        task.finished_at = datetime.now(UTC).isoformat()
        try:
            # write_bytes: text mode would translate \n to \r\n on
            # Windows, doubling the \r already in captured output.
            (settings.tasks_dir / f"{task.task_id}.stdout.txt").write_bytes(
                task.stdout.encode("utf-8", errors="replace")[
                    -MAX_OUTPUT_BYTES_PER_TASK:])
            (settings.tasks_dir / f"{task.task_id}.stderr.txt").write_bytes(
                task.stderr.encode("utf-8", errors="replace")[
                    -MAX_OUTPUT_BYTES_PER_TASK:])
        except Exception:
            pass
    else:
        task.finished_at = datetime.now(UTC).isoformat()
    task.save()
    task.record_event("exit", returncode=task.returncode,
                      status=task.status, error=task.error)
    task.mark_finished()


def run_task(task: TaskInfo):
    # /exec returns immediately; the bubble must keep showing
    # 执行命令 until the command itself finishes.
    _activity_op = activity.begin_background(EXEC)
    task.status = "running"
    task.save()
    logger.info("exec start task=%s program=%s args=%s cwd=%s detached=%s",
                task.task_id, task.program, redact_args(task.args),
                task.cwd, task.detached)
    try:
        if task.detached:
            out_f = open(settings.tasks_dir / f"{task.task_id}.stdout.txt",
                         "ab", buffering=0)
            err_f = open(settings.tasks_dir / f"{task.task_id}.stderr.txt",
                         "ab", buffering=0)
            flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            proc = subprocess.Popen(
                [task.program, *task.args], cwd=task.cwd, shell=False,
                stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f,
                creationflags=flags, close_fds=True)
            task.pid = proc.pid
            task.status = "detached"
            task.returncode = None
            task.record_event("start", pid=proc.pid)
            logger.info("exec detached task=%s pid=%s",
                        task.task_id, proc.pid)
            return
        proc = subprocess.Popen(
            [task.program, *task.args], cwd=task.cwd, shell=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_exec_creation_flags(),
            startupinfo=_hidden_startupinfo(), close_fds=True)
        task._proc = proc
        task.pid = proc.pid
        task.started_mono = time.monotonic()
        task.last_activity_mono = task.started_mono
        task.last_activity_at = datetime.now(UTC).isoformat()
        task.save()
        task.record_event("start", pid=proc.pid)
        # Incremental readers (0.10.48): output lands live so
        # /tasks/{id} and /progress show real progress instead of
        # silence until exit (communicate buffered everything).
        def _reader(stream, kind):
            try:
                for raw in iter(stream.readline, b""):
                    text = decode_bytes(raw)
                    if kind == "stdout":
                        task.stdout = (task.stdout + text)[
                            -MAX_OUTPUT_BYTES_PER_TASK:]
                    else:
                        task.stderr = (task.stderr + text)[
                            -MAX_OUTPUT_BYTES_PER_TASK:]
                    task.last_activity_mono = time.monotonic()
                    task.last_activity_at = datetime.now(UTC).isoformat()
                    task.record_event(kind, text=text.rstrip("\r\n"))
            except Exception:
                pass
        readers = [threading.Thread(target=_reader, args=(proc.stdout, "stdout"), daemon=True),
                   threading.Thread(target=_reader, args=(proc.stderr, "stderr"), daemon=True)]
        for r in readers:
            r.start()
        try:
            proc.wait(timeout=task.timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            for r in readers:
                r.join(timeout=2)
            task.returncode = proc.returncode
            task.status = "failed"
            task.error = f"timeout after {task.timeout}s (process tree killed)"
            logger.info("exec timeout task=%s returncode=%s",
                        task.task_id, task.returncode)
            return
        for r in readers:
            r.join(timeout=2)
        task.returncode = proc.returncode
        task.status = "done" if proc.returncode == 0 else "failed"
    except FileNotFoundError:
        task.status = "failed"
        task.error = f"program not found: {task.program}"
    except Exception as e:
        task.status = "failed"
        task.error = str(e)
    finally:
        _finalize_task(task)
        activity.finish(_activity_op)
        logger.info("exec finish task=%s status=%s returncode=%s pid=%s",
                    task.task_id, task.status, task.returncode, task.pid)


def _exec_response(task: TaskInfo, created: bool) -> dict:
    out = {"task_id": task.task_id, "status": task.status,
           "deduplicated": not created, "request_id": task.request_id,
           "progress": task.progress(
               tails=task.status not in _FINISHED)}
    if task.status in _FINISHED:
        full = task.to_dict()
        for key in ("returncode", "stdout", "stderr", "error",
                    "stdout_truncated", "stderr_truncated",
                    "stdout_lines", "stderr_lines",
                    "stdout_file", "stderr_file", "pid",
                    "latest_seq"):
            out[key] = full[key]
    return out


@router.post("/exec", dependencies=[Depends(require_auth)])
def exec_cmd(req: ExecRequest):
    """Start a command.  Optional request_id makes retries safe
    (same id+payload returns the existing task, never re-runs);
    optional wait_seconds (<=120) waits inline so a fast command
    completes in ONE round trip instead of POST + poll."""
    task, created = _create_or_dedupe(req)
    if created:
        threading.Thread(target=run_task, args=(task,),
                         daemon=True).start()
    wait = max(0.0, min(120.0, float(req.wait_seconds or 0.0)))
    if wait > 0 and task.status not in _FINISHED:
        task.done_event.wait(timeout=wait)
    return _exec_response(task, created)


@router.get("/tasks/{task_id}", dependencies=[Depends(require_auth)])
def get_task(task_id: str,
             wait: float = Query(default=0.0, ge=0, le=120)):
    """Task status/output.  wait>0 long-polls until the task
    finishes or the wait elapses (one request instead of polling)."""
    with TASKS_LOCK:
        task = TASKS.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if wait > 0 and task.status not in _FINISHED:
        task.done_event.wait(timeout=wait)
    return task.to_dict()


@router.get("/tasks/{task_id}/output", dependencies=[Depends(require_auth)])
def get_task_output(task_id: str,
                    stream: str = Query(default="stdout")):
    """Full (untruncated) stdout/stderr as text/plain. Inline
    exec/task responses carry head+tail only; fetch this (or read
    stdout_file/stderr_file) only when the middle matters."""
    if stream not in ("stdout", "stderr"):
        raise HTTPException(status_code=400,
                            detail="stream must be stdout or stderr")
    with TASKS_LOCK:
        task = TASKS.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    text = task.stdout if stream == "stdout" else task.stderr
    if not text:  # detached / evicted-from-memory: file is truth
        path = task.output_file(stream)
        if path.is_file():
            text = path.read_bytes().decode("utf-8", errors="replace")
    return PlainTextResponse(text)


@router.get("/tasks/{task_id}/events", dependencies=[Depends(require_auth)])
def get_task_events(task_id: str,
                    after_seq: int = Query(default=0, ge=0),
                    wait: float = Query(default=0.0, ge=0, le=60),
                    limit: int = Query(default=1000, ge=1, le=10000)):
    """Sequenced stream events past after_seq (resume substrate).
    wait>0 blocks until a new event, task finish, or timeout."""
    with TASKS_LOCK:
        task = TASKS.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    if wait > 0:
        events = task.wait_events(after_seq, wait)[:limit]
    else:
        events = task.events_after(after_seq, limit)
    return {"task_id": task_id, "status": task.status,
            "finished": task.done_event.is_set(),
            "events": events, "latest_seq": task.latest_seq}


def progress_summary(limit: int = 10, *,
                     include_finished: bool = True,
                     tails: bool = True) -> dict:
    """One-call long-operation progress: running exec tasks with
    elapsed/last-activity/stuck fields + recent finishes.

    Token discipline: finished tasks never carry output tails
    (their result was already returned once; repeating the tail
    in every piggybacked snapshot is pure duplication).
    ``include_finished=False, tails=False`` is the snapshot
    piggyback shape: running state only, no history."""
    with TASKS_LOCK:
        tasks = sorted(TASKS.values(), key=lambda t: t.created_at,
                       reverse=True)
    running = [t for t in tasks if t.status in ("queued", "running")]
    recent = [t for t in tasks if t.status in _FINISHED][:limit] \
        if include_finished else []
    def slim(t, with_tails):
        return {"task_id": t.task_id, "status": t.status,
                "program": t.program, "pid": t.pid,
                "returncode": t.returncode, "error": t.error,
                "created_at": t.created_at,
                "finished_at": t.finished_at,
                "progress": t.progress(tails=with_tails)}
    return {"running": [slim(t, tails) for t in running],
            "running_count": len(running),
            "recent_finished": [slim(t, False) for t in recent]}


@router.get("/progress", dependencies=[Depends(require_auth)])
def get_progress():
    """All long operations in ONE call: running exec tasks
    (elapsed, last activity, output tail, stuck_suspected) and
    recent finishes. No ceremony, no per-task polling chain."""
    return {"ok": True, **progress_summary()}


# ------------------------------------------------------------ streaming

class ExecStreamRequest(ExecRequest):
    heartbeat_seconds: float = 5.0
    # Resume: only events with seq > after_seq are sent.  Pair with
    # request_id (same id+payload) to reattach to a running stream.
    after_seq: int = 0


def _run_stream_task(task: TaskInfo, heartbeat: float) -> None:
    """Background runner for a streamed command; every output line
    lands in the task's sequenced event log, subscribers replay /
    follow from any seq."""
    _activity_op = activity.begin_background(EXEC)
    logger.info("exec stream start task=%s program=%s args=%s cwd=%s",
                task.task_id, task.program, redact_args(task.args),
                task.cwd)
    try:
        proc = subprocess.Popen(
            [task.program, *task.args], cwd=task.cwd, shell=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_exec_creation_flags(),
            startupinfo=_hidden_startupinfo(), close_fds=True)
    except FileNotFoundError:
        task.status = "failed"
        task.error = f"program not found: {task.program}"
        task.record_event("error", error=task.error)
        _finalize_task(task)
        activity.finish(_activity_op)
        return
    except Exception as exc:
        task.status = "failed"
        task.error = str(exc)
        task.record_event("error", error=task.error)
        _finalize_task(task)
        activity.finish(_activity_op)
        return

    task._proc = proc
    task.pid = proc.pid
    task.status = "running"
    task.save()
    task.record_event("start", pid=proc.pid)
    lines: queue.Queue = queue.Queue()

    def reader(stream, kind: str) -> None:
        try:
            for raw in iter(stream.readline, b""):
                lines.put((kind, decode_bytes(raw).rstrip("\r\n")))
        except Exception:
            pass
        finally:
            lines.put((kind, None))  # EOF sentinel

    for stream, kind in ((proc.stdout, "stdout"), (proc.stderr, "stderr")):
        threading.Thread(target=reader, args=(stream, kind),
                         daemon=True).start()

    deadline = time.monotonic() + task.timeout
    open_streams = 2
    timed_out = False
    try:
        while open_streams > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if timed_out:
                    break  # grace period over; pipes held by a survivor
                timed_out = True
                _kill_tree(proc)
                deadline = time.monotonic() + 5  # drain grace period
                remaining = 5
            try:
                kind, line = lines.get(timeout=min(heartbeat, remaining))
            except queue.Empty:
                if proc.poll() is not None and lines.empty():
                    break
                task.record_event("heartbeat")
                continue
            if line is None:
                open_streams -= 1
                continue
            if kind == "stdout":
                task.stdout += line + "\n"
            else:
                task.stderr += line + "\n"
            task.record_event(kind, line=line)
    finally:
        try:
            proc.wait(timeout=5)
        except Exception:
            _kill_tree(proc)
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        task.returncode = proc.returncode
        if timed_out:
            task.status = "failed"
            task.error = (f"timeout after {task.timeout}s "
                          "(process tree killed)")
        elif task.client_disconnected and proc.returncode not in (0, None) \
                and task.status == "running":
            task.status = "failed"
            task.error = "client disconnected (process tree killed)"
        else:
            task.status = "done" if proc.returncode == 0 else "failed"
        _finalize_task(task)
        activity.finish(_activity_op)
        logger.info("exec stream finish task=%s status=%s returncode=%s",
                    task.task_id, task.status, task.returncode)


def _subscribe(task: TaskInfo, after_seq: int):
    """Yield recorded events past after_seq, then follow live until
    the exit event.  Disconnect: kill only when the stream has no
    request_id (nothing to resume with)."""
    seq = max(0, int(after_seq or 0))
    try:
        while True:
            events = task.wait_events(seq, timeout=30.0)
            for event in events:
                seq = event["seq"]
                yield event
                if event["type"] == "exit":
                    return
            if not events and task.done_event.is_set():
                # Finished but exit event already consumed / pruned.
                return
    except GeneratorExit:
        if not task.request_id and task.status not in _FINISHED:
            task.client_disconnected = True
            if task._proc is not None and task._proc.poll() is None:
                _kill_tree(task._proc)
        raise


@router.post("/exec/stream", dependencies=[Depends(require_auth)])
def exec_stream(req: ExecStreamRequest):
    """Stream a command's output as NDJSON (one JSON object per line).

    Events carry monotonically increasing ``seq``.  With a
    ``request_id``, disconnecting does NOT kill the command:
    reconnect with the same request_id+payload and
    ``after_seq=<last seq seen>`` to resume exactly where you left
    off.  Without a request_id, disconnect kills the process tree
    (historical behaviour).  Detached mode does not apply here."""
    if req.detached:
        raise HTTPException(
            status_code=400,
            detail="detached is not supported for /exec/stream; use /exec")
    task, created = _create_or_dedupe(req)
    if created:
        heartbeat = max(1.0, min(60.0, float(req.heartbeat_seconds or 5.0)))
        threading.Thread(target=_run_stream_task, args=(task, heartbeat),
                         daemon=True).start()

    def body():
        for item in _subscribe(task, req.after_seq):
            yield json.dumps(item, ensure_ascii=False) + "\n"

    return StreamingResponse(
        body(), media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no",
                 "X-FastMesh-Task-Id": task.task_id,
                 "X-FastMesh-Deduplicated": "0" if created else "1"})

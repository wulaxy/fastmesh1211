"""Background task execution and persistence."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .activity import EXEC
from .activity import manager as activity
from .core import logger, psutil, settings
from .security import redact_args, require_token
from .util import decode_bytes, truncate

router = APIRouter()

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
    program: str
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    timeout: int | None = 300
    detached: bool = False


class TaskInfo:
    def __init__(self, task_id, program, args, cwd, timeout):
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
            "error": self.error,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "pid": self.pid,
            "detached": self.detached,
        }

    def save(self):
        try:
            d=self.to_dict(); d["stdout"]=self.stdout; d["stderr"]=self.stderr
            tmp=settings.tasks_dir / f"{self.task_id}.json.tmp"
            tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            tmp.replace(settings.tasks_dir / f"{self.task_id}.json")
        except Exception:
            pass


TASKS: dict[str, TaskInfo] = {}
TASKS_LOCK = threading.Lock()

def _load_persisted_tasks():
    try:
        files=sorted(settings.tasks_dir.glob("*.json"), key=lambda x: x.stat().st_mtime)[-500:]
    except Exception:
        return
    for f in files:
        try:
            d=json.loads(f.read_text(encoding="utf-8"))
            t=TaskInfo(d["task_id"], d.get("program",""), d.get("args") or [], d.get("cwd"), 300)
            t.status=d.get("status","failed"); t.returncode=d.get("returncode")
            t.stdout=d.get("stdout") or ""; t.stderr=d.get("stderr") or ""
            t.error=d.get("error"); t.created_at=d.get("created_at") or t.created_at
            t.finished_at=d.get("finished_at"); t.pid=d.get("pid"); t.detached=bool(d.get("detached"))
            if t.status in ("queued","running"):
                t.status="failed"; t.error="interrupted by service restart"
                t.finished_at=datetime.now(UTC).isoformat(); t.save()
            TASKS[t.task_id]=t
        except Exception:
            continue
_load_persisted_tasks()


def _kill_tree(proc):
    try:
        if psutil is not None:
            try:
                parent=psutil.Process(proc.pid)
                children=parent.children(recursive=True)
            except Exception:
                children=[]
            for c in children:
                try: c.kill()
                except Exception: pass
            try: parent.kill()
            except Exception: pass
            try: psutil.wait_procs(children+[parent], timeout=3)
            except Exception: pass
            return
    except Exception:
        pass
    try: proc.kill()
    except Exception: pass

def run_task(task: TaskInfo):
    # /exec returns immediately; the bubble must keep showing
    # 执行命令 until the command itself finishes.
    _activity_op = activity.begin_background(EXEC)
    task.status = "running"; task.save()
    logger.info("exec start task=%s program=%s args=%s cwd=%s detached=%s",
                task.task_id, task.program, redact_args(task.args), task.cwd, task.detached)
    try:
        if task.detached:
            # For GUI / long-lived programs: no pipes to inherit, stdin closed,
            # new process group + detached, task returns immediately with pid.
            out_f=open(settings.tasks_dir / f"{task.task_id}.stdout.txt", "ab", buffering=0)
            err_f=open(settings.tasks_dir / f"{task.task_id}.stderr.txt", "ab", buffering=0)
            flags=getattr(subprocess,"DETACHED_PROCESS",0)|getattr(subprocess,"CREATE_NEW_PROCESS_GROUP",0)
            proc=subprocess.Popen([task.program, *task.args], cwd=task.cwd, shell=False,
                                  stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f,
                                  creationflags=flags, close_fds=True)
            task.pid=proc.pid; task.status="detached"; task.returncode=None
            logger.info("exec detached task=%s pid=%s", task.task_id, proc.pid)
            return
        proc = subprocess.Popen(
            [task.program, *task.args], cwd=task.cwd, shell=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=_exec_creation_flags(), startupinfo=_hidden_startupinfo(), close_fds=True)
        task.pid=proc.pid; task.save()
        try:
            out_b, err_b = proc.communicate(timeout=task.timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                out_b, err_b = proc.communicate(timeout=5)
            except Exception:
                # Pipes still held by a survivor: do not hang forever.
                try: proc.kill()
                except Exception: pass
                out_b, err_b = b"", b""
            task.returncode = proc.returncode
            task.stdout = decode_bytes(out_b or b""); task.stderr = decode_bytes(err_b or b"")
            task.status = "failed"; task.error = f"timeout after {task.timeout}s (process tree killed)"
            logger.info("exec timeout task=%s returncode=%s", task.task_id, task.returncode)
            return
        task.returncode = proc.returncode
        task.stdout = decode_bytes(out_b); task.stderr = decode_bytes(err_b)
        task.status = "done" if proc.returncode == 0 else "failed"
    except FileNotFoundError:
        task.status = "failed"; task.error = f"program not found: {task.program}"
    except Exception as e:
        task.status = "failed"; task.error = str(e)
    finally:
        if task.status != "detached":
            task.finished_at = datetime.now(UTC).isoformat()
            try:
                (settings.tasks_dir / f"{task.task_id}.stdout.txt").write_text(task.stdout, encoding="utf-8")
                (settings.tasks_dir / f"{task.task_id}.stderr.txt").write_text(task.stderr, encoding="utf-8")
            except Exception:
                pass
        else:
            task.finished_at = datetime.now(UTC).isoformat()
        task.save()
        activity.finish(_activity_op)
        logger.info("exec finish task=%s status=%s returncode=%s pid=%s",
                    task.task_id, task.status, task.returncode, task.pid)


@router.post("/exec", dependencies=[Depends(require_token)])
def exec_cmd(req: ExecRequest):
    task_id = uuid.uuid4().hex[:16]
    task = TaskInfo(task_id, req.program, req.args, req.cwd, req.timeout or 300)
    task.detached = bool(req.detached)
    with TASKS_LOCK:
        TASKS[task_id] = task
    task.save()
    threading.Thread(target=run_task, args=(task,), daemon=True).start()
    return {"task_id": task_id, "status": "queued"}


@router.get("/tasks/{task_id}", dependencies=[Depends(require_token)])
def get_task(task_id: str):
    with TASKS_LOCK:
        task = TASKS.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    return task.to_dict()


# ------------------------------------------------------------ streaming

class ExecStreamRequest(ExecRequest):
    heartbeat_seconds: float = 5.0


def _stream_events(req: ExecStreamRequest):
    """Yield NDJSON event dicts for one streamed command.

    Events: start {task_id,pid} · stdout/stderr {line} · heartbeat ·
    exit {returncode,status,error} · error {error}. The task is also
    persisted like a normal /exec task, so GET /tasks/{id} works after
    (or during) the stream. If the client disconnects, the generator is
    closed and the process tree is killed rather than left running
    unattended; the same happens on timeout.
    """
    task_id = uuid.uuid4().hex[:16]
    task = TaskInfo(task_id, req.program, req.args, req.cwd,
                    req.timeout or 300)
    with TASKS_LOCK:
        TASKS[task_id] = task
    task.save()
    heartbeat = max(1.0, min(60.0, float(req.heartbeat_seconds or 5.0)))
    seq = 0

    def event(kind: str, **fields) -> dict:
        nonlocal seq
        seq += 1
        return {"seq": seq, "type": kind,
                "ts": datetime.now(UTC).isoformat(), **fields}

    logger.info("exec stream start task=%s program=%s args=%s cwd=%s",
                task_id, req.program, redact_args(req.args), req.cwd)
    try:
        proc = subprocess.Popen(
            [req.program, *req.args], cwd=req.cwd, shell=False,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_exec_creation_flags(), startupinfo=_hidden_startupinfo(),
            close_fds=True)
    except FileNotFoundError:
        task.status = "failed"
        task.error = f"program not found: {req.program}"
        task.finished_at = datetime.now(UTC).isoformat()
        task.save()
        yield event("error", task_id=task_id, error=task.error)
        yield event("exit", task_id=task_id, returncode=None,
                    status="failed", error=task.error)
        return
    except Exception as exc:
        task.status = "failed"
        task.error = str(exc)
        task.finished_at = datetime.now(UTC).isoformat()
        task.save()
        yield event("error", task_id=task_id, error=task.error)
        yield event("exit", task_id=task_id, returncode=None,
                    status="failed", error=task.error)
        return

    task.pid = proc.pid
    task.status = "running"
    task.save()
    lines: queue.Queue = queue.Queue()

    def reader(stream, kind: str) -> None:
        try:
            for raw in iter(stream.readline, b""):
                lines.put((kind, decode_bytes(raw).rstrip("\r\n")))
        except Exception:
            pass
        finally:
            lines.put((kind, None))  # EOF sentinel

    threads = [threading.Thread(target=reader, args=(proc.stdout, "stdout"),
                                 daemon=True),
               threading.Thread(target=reader, args=(proc.stderr, "stderr"),
                                 daemon=True)]
    for thread in threads:
        thread.start()

    deadline = time.monotonic() + task.timeout
    open_streams = 2
    timed_out = False
    disconnected = False
    try:
        yield event("start", task_id=task_id, pid=proc.pid)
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
                yield event("heartbeat", task_id=task_id)
                continue
            if line is None:
                open_streams -= 1
                continue
            if kind == "stdout":
                task.stdout += line + "\n"
            else:
                task.stderr += line + "\n"
            yield event(kind, task_id=task_id, line=line)
    except GeneratorExit:
        # Client went away mid-stream: do not leave the command running.
        disconnected = True
        if proc.poll() is None:
            _kill_tree(proc)
        raise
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
        elif disconnected:
            task.status = "failed"
            task.error = "client disconnected (process tree killed)"
        else:
            task.status = "done" if proc.returncode == 0 else "failed"
        task.finished_at = datetime.now(UTC).isoformat()
        try:
            (settings.tasks_dir / f"{task_id}.stdout.txt").write_text(
                task.stdout, encoding="utf-8")
            (settings.tasks_dir / f"{task_id}.stderr.txt").write_text(
                task.stderr, encoding="utf-8")
        except Exception:
            pass
        task.save()
        logger.info("exec stream finish task=%s status=%s returncode=%s",
                    task_id, task.status, task.returncode)
    yield event("exit", task_id=task_id, returncode=task.returncode,
                status=task.status, error=task.error)


@router.post("/exec/stream", dependencies=[Depends(require_token)])
def exec_stream(req: ExecStreamRequest):
    """Stream a command's output as NDJSON (one JSON object per line).

    Long-lived response: stdout/stderr lines arrive as they are printed,
    a heartbeat event is emitted every ``heartbeat_seconds`` while the
    command is silent, and a final exit event carries the return code.
    Detached mode does not apply here; use POST /exec for GUI programs.
    """
    if req.detached:
        raise HTTPException(
            status_code=400,
            detail="detached is not supported for /exec/stream; use /exec")

    def body():
        for item in _stream_events(req):
            yield json.dumps(item, ensure_ascii=False) + "\n"

    return StreamingResponse(
        body(), media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

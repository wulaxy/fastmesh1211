"""Background task execution and persistence."""
from __future__ import annotations

import json
import subprocess
import threading
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .core import logger, psutil, settings
from .security import redact_args, require_token
from .util import decode_bytes, truncate

router = APIRouter()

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
        self.created_at = datetime.now(timezone.utc).isoformat()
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
                t.finished_at=datetime.now(timezone.utc).isoformat(); t.save()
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
            creationflags=getattr(subprocess,"CREATE_NEW_PROCESS_GROUP",0), close_fds=True)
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
            task.finished_at = datetime.now(timezone.utc).isoformat()
            try:
                (settings.tasks_dir / f"{task.task_id}.stdout.txt").write_text(task.stdout, encoding="utf-8")
                (settings.tasks_dir / f"{task.task_id}.stderr.txt").write_text(task.stderr, encoding="utf-8")
            except Exception:
                pass
        else:
            task.finished_at = datetime.now(timezone.utc).isoformat()
        task.save()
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

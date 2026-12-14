"""System information route."""
from __future__ import annotations

import sys

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .core import psutil
from .security import require_token

router = APIRouter()

# Prime psutil's CPU sampler at import: cpu_percent(interval=None)
# reports usage since the previous call, so the first real request
# gets a meaningful value without blocking for a sampling interval
# (interval=0.2 used to add a flat 200ms to every /system call).
if psutil is not None:
    try:
        psutil.cpu_percent(interval=None)
    except Exception:
        pass


def _top_processes_native(limit: int = 8) -> list[dict] | None:
    """Top processes by working set via one NtQuerySystemInformation
    call (Windows).  psutil's per-process memory_info() opens every
    process individually — measured ~350ms for ~250 processes on the
    target PC, vs ~2ms for the single syscall.  Returns None on any
    failure so the caller falls back to psutil."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        ntdll = ctypes.windll.ntdll
        size = 1 << 20
        while True:
            buf = ctypes.create_string_buffer(size)
            ret_len = wintypes.ULONG(0)
            status = ntdll.NtQuerySystemInformation(
                5, buf, size, ctypes.byref(ret_len))  # SystemProcessInformation
            if status == 0:
                break
            if status & 0xFFFFFFFF == 0xC0000004:  # STATUS_INFO_LENGTH_MISMATCH
                size = max(ret_len.value + 65536, size * 2)
                if size > 64 << 20:
                    return None
                continue
            return None
        # 64-bit SYSTEM_PROCESS_INFORMATION layout (stable since Vista):
        # NextEntryOffset u32 @0x00, ImageName UNICODE_STRING @0x38
        # (Length u16, Buffer ptr @0x40), UniqueProcessId ptr @0x50,
        # WorkingSetSize ptr @0x90.
        rows = []
        base = ctypes.addressof(buf)
        off = 0
        while True:
            rec = base + off
            next_off = ctypes.c_uint32.from_address(rec).value
            name_len = ctypes.c_uint16.from_address(rec + 0x38).value
            name_ptr = ctypes.c_void_p.from_address(rec + 0x40).value
            name = ""
            if name_ptr and name_len:
                name = ctypes.wstring_at(name_ptr, name_len // 2)
            pid = ctypes.c_void_p.from_address(rec + 0x50).value or 0
            rss = ctypes.c_size_t.from_address(rec + 0x90).value
            if pid:
                rows.append({"pid": int(pid), "name": name,
                             "memory_rss": int(rss)})
            if not next_off:
                break
            off += next_off
        if not rows:
            return None
        total = psutil.virtual_memory().total if psutil else 0
        rows.sort(key=lambda r: r["memory_rss"], reverse=True)
        top = rows[:limit]
        for row in top:
            row["memory_percent"] = round(
                row["memory_rss"] * 100.0 / total, 2) if total else 0.0
        return top
    except Exception:
        return None


def _top_processes_psutil(limit: int = 8) -> list[dict]:
    procs = []
    for p in psutil.process_iter(["pid", "name", "memory_info",
                                  "memory_percent"]):
        try:
            info = p.info
            rss = info["memory_info"].rss if info.get("memory_info") else 0
            procs.append({
                "pid": info["pid"],
                "name": info.get("name") or "",
                "memory_rss": rss,
                "memory_percent": round(info.get("memory_percent") or 0, 2),
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    procs.sort(key=lambda x: x["memory_rss"], reverse=True)
    return procs[:limit]

@router.get("/system", dependencies=[Depends(require_token)])
def system_info():
    if psutil is None:
        raise HTTPException(status_code=500, detail="psutil is not available")
    try:
        # Non-blocking: average since the previous /system call (or
        # since service start for the first call).
        cpu_percent = psutil.cpu_percent(interval=None)
    except Exception:
        cpu_percent = None
    mem = psutil.virtual_memory()
    disks = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except Exception:
            continue
        disks.append({
            "device": part.device,
            "mountpoint": part.mountpoint,
            "fstype": part.fstype,
            "total": usage.total,
            "used": usage.used,
            "free": usage.free,
            "percent": usage.percent,
        })
    try:
        top = _top_processes_native()
        if top is None:
            top = _top_processes_psutil()
    except Exception:
        top = []
    return {
        "cpu": {
            "percent": cpu_percent,
            "count_logical": psutil.cpu_count(logical=True),
            "count_physical": psutil.cpu_count(logical=False),
        },
        "memory": {
            "total": mem.total,
            "available": mem.available,
            "used": mem.used,
            "percent": mem.percent,
        },
        "disks": disks,
        "process_count": len(psutil.pids()),
        "top_processes": top,
    }


class ProcessKill(BaseModel):
    pid: int
    create_time: float


@router.get("/system/processes", dependencies=[Depends(require_token)])
def list_processes(limit: int = 100, name_contains: str = ""):
    """Processes with pid/name/create_time (kill needs both)."""
    if psutil is None:
        raise HTTPException(500, "psutil is not available")
    rows = []
    needle = name_contains.lower()
    for proc in psutil.process_iter(
            ["pid", "name", "create_time", "memory_info"]):
        try:
            info = proc.info
            if needle and needle not in (info.get("name") or "").lower():
                continue
            rows.append({
                "pid": info["pid"], "name": info.get("name") or "",
                "create_time": info.get("create_time"),
                "memory_rss": info["memory_info"].rss
                if info.get("memory_info") else 0})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    rows.sort(key=lambda r: r["memory_rss"], reverse=True)
    return {"processes": rows[:max(1, min(500, limit))],
            "count": len(rows)}


@router.post("/system/process-kill",
             dependencies=[Depends(require_token)])
def kill_process(req: ProcessKill):
    """Kill by pid+create_time only (never by name; PID reuse is a
    409, not a wrong kill). Advanced/destructive."""
    if psutil is None:
        raise HTTPException(500, "psutil is not available")
    try:
        proc = psutil.Process(req.pid)
        actual = proc.create_time()
    except psutil.NoSuchProcess:
        raise HTTPException(404, "process not found") from None
    if abs(actual - req.create_time) > 1.0:
        raise HTTPException(409, detail={
            "ok": False, "code": "PID_REUSED",
            "message": "pid now belongs to a different process"})
    name = proc.name()
    proc.kill()
    try:
        proc.wait(timeout=5)
        gone = True
    except Exception:
        gone = not psutil.pid_exists(req.pid)
    return {"pid": req.pid, "name": name, "killed": gone,
            "evidence": {"effect_status": "confirmed" if gone
                         else "not_confirmed",
                         "condition": {"kind": "process_exists",
                                       "pid": req.pid},
                         "observed": {"pid": req.pid,
                                      "exists": not gone},
                         "source": "process",
                         "freshness": "just_observed"}}

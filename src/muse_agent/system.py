"""System information route."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from .core import psutil
from .security import require_token

router = APIRouter()

@router.get("/system", dependencies=[Depends(require_token)])
def system_info():
    if psutil is None:
        raise HTTPException(status_code=500, detail="psutil is not available")
    try:
        cpu_percent = psutil.cpu_percent(interval=0.2)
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
    top = []
    try:
        procs = []
        for p in psutil.process_iter(["pid", "name", "memory_info", "memory_percent"]):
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
        top = procs[:8]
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

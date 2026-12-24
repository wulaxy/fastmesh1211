"""Launch FastMesh1211 (tray shell + service) detached.

Single entry for both launcher.py and run.bat; logs go to the
configured runtime log_dir (data/logs), not BASE/logs.
"""
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "src"))
from fastmesh1211.core import settings  # noqa: E402

settings.log_dir.mkdir(parents=True, exist_ok=True)
log = open(settings.log_dir / "launcher.log", "ab", buffering=0)
exe = BASE / "fastmesh1211.exe"
pythonw = BASE / ".venv" / "Scripts" / "pythonw.exe"
if exe.is_file():
    command = [str(exe), "--tray"]
elif pythonw.is_file():
    command = [str(pythonw), str(BASE / "scripts" / "app.py"), "--tray"]
else:
    log.close()
    raise SystemExit(
        "找不到 fastmesh1211.exe 或 .venv/Scripts/pythonw.exe，"
        "请先安装依赖或运行安装包")
flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
)
proc = subprocess.Popen(
    command, cwd=str(BASE), stdout=log, stderr=subprocess.STDOUT,
    stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True,
)
log.close()
print(f"started pid={proc.pid}")

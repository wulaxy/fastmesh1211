"""Launch FastMesh1211 (tray shell + service) detached."""
import subprocess
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
(BASE / "logs").mkdir(exist_ok=True)
log = open(BASE / "logs" / "launcher.log", "ab", buffering=0)
pythonw = BASE / ".venv" / "Scripts" / "pythonw.exe"
exe = BASE / "fastmesh1211.exe"
command = ([str(exe), "--tray"] if exe.is_file()
           else [str(pythonw), str(BASE / "scripts" / "app.py"), "--tray"])
flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
)
proc = subprocess.Popen(
    command, cwd=str(BASE), stdout=log, stderr=subprocess.STDOUT,
    stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True,
)
print(f"started pid={proc.pid}")

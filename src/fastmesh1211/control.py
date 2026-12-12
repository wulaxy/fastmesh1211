"""Headless control logic for the desktop shell.

Everything the GUI needs that does not require a display lives here so
it can be unit-tested on any platform: service state file, health
probe, start/stop, config edits (token / allowed IPs), autostart
(scheduled task) commands, log tailing and small formatting helpers.

The GUI process and the service process are separate: the shell
spawns ``--service`` as a child (or attaches to an already-running
service) and controls it through the state file + PID. If the GUI
dies, the service keeps running.
"""
from __future__ import annotations

import ipaddress
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__
from .config import Settings

TASK_NAME = "FastMesh1211"
STATE_FILENAME = "service.json"
SHOW_FLAG = ".show-window"
ENSURE_FLAG = ".ensure-service"
ACTIVE_FLAG = ".agent-active"
# Tray -> service: "let the Agent continue" after a user takeover.
RESUME_FLAG = ".resume-agent"
# Service -> tray/panel: current control state (normal/user_takeover/
# resuming), so the tray menu can offer the resume fallback.
CONTROL_STATE_FILENAME = ".control-state.json"

MODES = ("window", "tray", "service", "help", "version", "selftest")


def parse_mode(argv: list[str] | None = None) -> str:
    """Map CLI arguments to a run mode.

    No arguments opens the main window (double-click behaviour);
    ``--tray`` starts hidden in the system tray (logon autostart);
    ``--service`` is the old headless service-only mode.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in args:
        return "selftest"
    if "--service" in args:
        return "service"
    if "--tray" in args:
        return "tray"
    if "--help" in args or "-h" in args:
        return "help"
    if "--version" in args or "-V" in args:
        return "version"
    return "window"


# ---------------------------------------------------------------- state file

def state_path(settings: Settings) -> Path:
    return settings.data_dir / STATE_FILENAME


def write_state(settings: Settings, *, mode: str = "service") -> dict:
    settings.ensure_dirs()
    state = {
        "pid": os.getpid(),
        "version": __version__,
        "host": settings.host,
        "port": settings.port,
        "mode": mode,
        "started_at": time.time(),
    }
    state_path(settings).write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return state


def read_state(settings: Settings) -> dict | None:
    try:
        data = json.loads(state_path(settings).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def clear_state(settings: Settings, pid: int | None = None) -> None:
    state = read_state(settings)
    if state is None:
        return
    if pid is not None and state.get("pid") != pid:
        return
    try:
        state_path(settings).unlink()
    except OSError:
        pass


def touch_flag(settings: Settings, name: str) -> None:
    """Signal the running GUI (show window / ensure service)."""
    try:
        settings.ensure_dirs()
        (settings.data_dir / name).write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def flag_mtime(settings: Settings, name: str) -> float:
    try:
        return (settings.data_dir / name).stat().st_mtime
    except OSError:
        return 0.0


def flag_value(settings: Settings, name: str) -> float:
    """Numeric flag content (touch_flag writes a timestamp), 0 if absent."""
    try:
        return float((settings.data_dir / name).read_text(
            encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0.0


def write_control_state(settings: Settings, state: dict) -> None:
    try:
        settings.ensure_dirs()
        path = settings.data_dir / CONTROL_STATE_FILENAME
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def read_control_state(settings: Settings) -> dict:
    try:
        data = json.loads((settings.data_dir
                           / CONTROL_STATE_FILENAME).read_text(
                               encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------- probing

def probe_host(host: str) -> str:
    return "127.0.0.1" if host in ("0.0.0.0", "::", "") else host


def probe_health(settings: Settings, timeout: float = 2.0) -> bool:
    """True when the service answers. A 403 also counts: the GUI runs
    on the same machine, whose own address is usually not in the
    agent allowlist, so the allowlist middleware rejects the probe
    even though the service is up."""
    url = f"http://{probe_host(settings.host)}:{settings.port}/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as exc:
        return exc.code == 403
    except Exception:
        return False


def service_pid(settings: Settings) -> int | None:
    state = read_state(settings)
    if state and isinstance(state.get("pid"), int):
        return state["pid"]
    return None


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil

        return psutil.pid_exists(pid)
    except Exception:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def service_status(settings: Settings) -> dict:
    """Snapshot for the GUI: running, pid, uptime, bind, version."""
    state = read_state(settings) or {}
    pid = state.get("pid") if isinstance(state.get("pid"), int) else None
    running = probe_health(settings)
    started_at = state.get("started_at")
    uptime = None
    if running and isinstance(started_at, (int, float)):
        uptime = max(0.0, time.time() - started_at)
    elif running and pid:
        try:
            import psutil

            uptime = max(0.0, time.time() - psutil.Process(pid).create_time())
        except Exception:
            uptime = None
    return {
        "running": running,
        "pid": pid if pid_alive(pid) else None,
        "host": settings.host,
        "port": settings.port,
        "version": state.get("version") or __version__,
        "uptime": uptime,
    }


# --------------------------------------------------------------- start / stop

def service_command(settings: Settings) -> list[str]:
    """Command line that launches the headless service process."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--service"]
    # Source deployment: prefer the app.py shim next to the config /
    # working directory (the venv may not have the package installed).
    candidates = []
    if settings.config_path:
        candidates.append(settings.config_path.parent / "app.py")
    candidates.append(Path.cwd() / "app.py")
    candidates.append(Path(__file__).resolve().parents[2] / "app.py")
    for app_py in candidates:
        if app_py.is_file():
            exe = sys.executable
            if sys.platform == "win32":
                pythonw = Path(exe).with_name("pythonw.exe")
                if pythonw.is_file():
                    exe = str(pythonw)
            return [exe, str(app_py), "--service"]
    return [sys.executable, "-m", "fastmesh1211", "--service"]


def start_service(settings: Settings) -> subprocess.Popen:
    """Spawn the service detached from the GUI's process group so a
    GUI crash/exit does not take the service down with it."""
    settings.ensure_dirs()
    log = open(settings.log_dir / "service-console.log", "ab", buffering=0)
    kwargs: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": log,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True
    cwd = settings.config_path.parent if settings.config_path else Path.cwd()
    return subprocess.Popen(service_command(settings), cwd=str(cwd), **kwargs)


def _looks_like_service(pid: int) -> bool:
    """Guard against killing an unrelated process reusing the PID."""
    try:
        import psutil

        proc = psutil.Process(pid)
        name = (proc.name() or "").lower()
        cmdline = " ".join(proc.cmdline() or []).lower()
    except Exception:
        return False
    if "fastmesh1211" in name:
        return True
    return ("app.py" in cmdline or "fastmesh1211" in cmdline) and (
        "python" in name)


def stop_service(settings: Settings, timeout: float = 8.0) -> bool:
    """Stop the service by PID from the state file. Returns True when
    the health probe confirms it is down (or it was never up)."""
    pid = service_pid(settings)
    if pid and pid != os.getpid() and pid_alive(pid) and _looks_like_service(pid):
        try:
            import psutil

            proc = psutil.Process(pid)
            children = proc.children(recursive=True)
            for child in children:
                try:
                    child.terminate()
                except Exception:
                    pass
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except Exception:
                proc.kill()
        except Exception:
            pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not probe_health(settings, timeout=1.0):
            clear_state(settings)
            return True
        time.sleep(0.3)
    return not probe_health(settings, timeout=1.0)


def wait_healthy(settings: Settings, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if probe_health(settings, timeout=2.0):
            return True
        time.sleep(0.5)
    return False


# -------------------------------------------------------------------- config

def _config_file(settings: Settings) -> Path:
    if settings.config_path:
        return settings.config_path
    return settings.data_dir / "config.json"


def save_config(settings: Settings, updates: dict) -> Path:
    """Merge updates into the JSON config file atomically, keeping
    unknown keys intact."""
    path = _config_file(settings)
    raw: dict = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                raw = loaded
        except ValueError:
            raw = {}
    raw.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(path)
    settings.config_path = path
    return path


def regenerate_token(settings: Settings) -> str:
    """Create a fresh token, persist it to config + token file.

    The old token stops working as soon as the service restarts;
    agents holding a copy must be updated.
    """
    token = secrets.token_urlsafe(32)
    settings.ensure_dirs()
    if settings.token_file:
        settings.token_file.parent.mkdir(parents=True, exist_ok=True)
        settings.token_file.write_text(token + "\n", encoding="utf-8")
        try:
            settings.token_file.chmod(0o600)
        except OSError:
            pass
    save_config(settings, {"token": token})
    settings.token = token
    return token


def validate_allowed_ips(text: str) -> list[str]:
    """Parse the GUI's allowed-IP list (one per line or comma/space
    separated). Raises ValueError with the offending entry."""
    entries = [e.strip() for chunk in text.replace(",", "\n").splitlines()
               for e in chunk.split() if e.strip()]
    for entry in entries:
        try:
            ipaddress.ip_address(entry)
        except ValueError:
            raise ValueError(f"不是有效的 IP 地址：{entry}") from None
    # De-duplicate, keep order.
    return list(dict.fromkeys(entries))


def save_allowed_ips(settings: Settings, ips: list[str]) -> Path:
    settings.allowed_ips = set(ips)
    return save_config(settings, {"allowed_ips": ips})


# ------------------------------------------------------------------ autostart

def autostart_action(settings: Settings) -> tuple[str, str, str]:
    """(execute, arguments, working_dir) for the logon scheduled task:
    tray mode, so logon brings up tray icon + background service."""
    if getattr(sys, "frozen", False):
        exe = sys.executable
        return exe, "--tray", str(Path(exe).resolve().parent)
    cmd = service_command(settings)
    # service_command ends with --service; the task wants --tray.
    args = cmd[1:-1] + ["--tray"]
    quoted = " ".join(f'"{a}"' if " " in a else a for a in args)
    workdir = str(settings.config_path.parent) if settings.config_path \
        else str(Path.cwd())
    return cmd[0], quoted, workdir


def autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        result = subprocess.run(
            ["schtasks", "/query", "/tn", TASK_NAME],
            capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return result.returncode == 0
    except Exception:
        return False


def autostart_script(settings: Settings) -> str:
    """PowerShell that registers the logon task. MultipleInstances
    Parallel matters: `schtasks /run` must start a second --tray
    instance (which touches the ensure-service flag) even while the
    tray shell is already running, otherwise SSH recovery cannot
    revive a dead service."""
    execute, arguments, workdir = autostart_action(settings)

    def q(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    return (
        f"$action = New-ScheduledTaskAction -Execute {q(execute)} "
        f"-Argument {q(arguments)} -WorkingDirectory {q(workdir)}; "
        "$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; "
        "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -MultipleInstances Parallel "
        "-ExecutionTimeLimit (New-TimeSpan -Seconds 0); "
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $action "
        "-Trigger $trigger -Settings $settings -Force | Out-Null"
    )


def set_autostart(settings: Settings, enabled: bool) -> None:
    """Register/remove the logon scheduled task (normal privileges,
    interactive session). Raises RuntimeError on failure."""
    if sys.platform != "win32":
        raise RuntimeError("开机自启仅支持 Windows 计划任务")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if not enabled:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             f"Unregister-ScheduledTask -TaskName '{TASK_NAME}' "
             "-Confirm:$false -ErrorAction SilentlyContinue"],
            capture_output=True, text=True, timeout=60, creationflags=flags)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "删除计划任务失败")
        return
    script = autostart_script(settings)
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", script],
        capture_output=True, text=True, timeout=60, creationflags=flags)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "注册计划任务失败")


# ---------------------------------------------------------------------- misc

def mask_token(token: str) -> str:
    if not token:
        return "（未生成）"
    if len(token) <= 8:
        return "••••••••"
    return f"{token[:4]}••••••••{token[-4:]}"


def format_uptime(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    seconds = int(seconds)
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days} 天 {hours} 小时 {minutes} 分"
    if hours:
        return f"{hours} 小时 {minutes} 分 {secs} 秒"
    if minutes:
        return f"{minutes} 分 {secs} 秒"
    return f"{secs} 秒"


def tail_log(settings: Settings, lines: int = 200) -> str:
    path = settings.log_dir / "agent.log"
    try:
        # Logs rotate at 2MB; reading the whole file is fine.
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "（暂无日志）"
    return "\n".join(text.splitlines()[-lines:])


def icon_path() -> Path | None:
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "icon.ico")
    candidates.append(Path(__file__).resolve().parents[2] / "assets" / "icon.ico")
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "icon.ico")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None

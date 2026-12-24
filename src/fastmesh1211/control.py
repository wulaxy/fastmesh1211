"""Headless control logic for the desktop shell.

Everything the GUI needs that does not require a display lives here so
it can be unit-tested on any platform: service state file, health
probe, start/stop, config edits (host / allowed IPs), autostart
(scheduled task) commands, log tailing and small formatting helpers.

The GUI process and the service process are separate: the shell
spawns ``--service`` as a child (or attaches to an already-running
service) and controls it through the state file + PID. If the GUI
dies, the service keeps running.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import MODES, __version__, parse_mode  # noqa: F401  (re-exported)
from .config import Settings
from .core import atomic_tmp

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
        tmp = atomic_tmp(path)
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
    # Raw socket instead of urllib.request: importing urllib.request
    # costs ~80ms and this module loads in both GUI and service at
    # startup, while the probe itself is one tiny HTTP request.
    import socket

    try:
        with socket.create_connection(
                (probe_host(settings.host), settings.port),
                timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\n"
                         b"Connection: close\r\n\r\n")
            data = sock.recv(128)
        parts = data.split(b" ", 2)
        return len(parts) > 1 and parts[1] in (b"200", b"403")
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
    if sys.platform == "win32":
        # ctypes instead of psutil: importing psutil into the GUI
        # process (first panel refresh) costs ~45ms + several MB for
        # what is one OpenProcess call.  PROCESS_QUERY_LIMITED_
        # INFORMATION = 0x1000; STILL_ACTIVE = 259.
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def service_status(settings: Settings) -> dict:
    """Snapshot for the GUI: running, pid, uptime, bind, version."""
    state = read_state(settings) or {}
    pid = state.get("pid") if isinstance(state.get("pid"), int) else None
    # Local probe answers in ~1ms when up; a long timeout here
    # would freeze the panel refresh if the service ever hangs.
    running = probe_health(settings, timeout=0.8)
    started_at = state.get("started_at")
    uptime = None
    if running and isinstance(started_at, (int, float)):
        uptime = max(0.0, time.time() - started_at)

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
        candidates.append(settings.config_path.parent / "scripts" / "app.py")
        candidates.append(settings.config_path.parent / "app.py")
    candidates.append(Path.cwd() / "scripts" / "app.py")
    candidates.append(Path.cwd() / "app.py")
    candidates.append(Path(__file__).resolve().parents[2] / "scripts" / "app.py")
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


def _is_service_process(name: str, cmdline: list[str],
                        exe_path: str | None = None,
                        self_exe: str | None = None) -> bool:
    """True only for a headless ``--service`` process of this app.

    The shipped binary is ``FastMesh.exe`` (GUI, tray and service are
    the same exe, told apart by arguments), so the name alone must
    never match: the window/tray process must not be killed, and an
    unrelated process reusing the PID must not match either.
    """
    name = (name or "").lower()
    args = [str(a).lower() for a in (cmdline or [])[1:]]
    if "--service" not in args:
        return False
    if name == "fastmesh.exe" or (
            name.startswith("fastmesh1211") and name.endswith(".exe")):
        return True
    if exe_path and self_exe:
        def norm(p: str) -> str:
            return os.path.normpath(p.replace("\\", "/")).lower()

        if norm(exe_path) == norm(self_exe):
            return True
    if "python" in name:
        joined = " ".join(args)
        return "app.py" in joined or "fastmesh1211" in joined
    return False


def _looks_like_service(pid: int) -> bool:
    """Guard against killing an unrelated process reusing the PID."""
    try:
        import psutil

        proc = psutil.Process(pid)
        return _is_service_process(
            proc.name() or "", proc.cmdline() or [],
            exe_path=proc.exe(),
            self_exe=sys.executable if getattr(sys, "frozen", False)
            else None)
    except Exception:
        return False


def _pid_matches_state(pid: int, started_at: object) -> bool:
    """PID-reuse guard: the process must have been created shortly
    before the service wrote its state file."""
    if not isinstance(started_at, (int, float)):
        return True
    try:
        import psutil

        created = psutil.Process(pid).create_time()
    except Exception:
        return False
    return -5.0 <= started_at - created <= 300.0


def _port_owner_pids(settings: Settings) -> list[int]:
    """PIDs listening on the service port (OwningProcess fallback).

    Used when the state file is missing/stale but the port still
    answers — e.g. a hung service orphaned by an earlier exit.
    Callers must still verify each PID is a ``--service`` process
    before terminating it; an unrelated listener is never killed.
    """
    pids: list[int] = []
    try:
        import psutil

        for conn in psutil.net_connections(kind="tcp"):
            laddr = getattr(conn, "laddr", None)
            if not laddr or laddr.port != settings.port:
                continue
            if getattr(conn, "status", "") != psutil.CONN_LISTEN:
                continue
            pid = getattr(conn, "pid", None)
            if isinstance(pid, int) and pid and pid not in pids:
                pids.append(pid)
    except Exception:
        pass
    if pids or sys.platform != "win32":
        return pids
    # psutil can be denied connection tables without elevation on
    # some Windows setups; Get-NetTCPConnection exposes the same
    # OwningProcess column the owner sees in diagnostics.
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             "Get-NetTCPConnection -State Listen -LocalPort "
             f"{int(settings.port)} -ErrorAction SilentlyContinue | "
             "Select-Object -ExpandProperty OwningProcess"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                pid = int(line)
                if pid and pid not in pids:
                    pids.append(pid)
    except Exception:
        pass
    return pids


def _terminate_pid(pid: int, timeout: float) -> None:
    import psutil

    proc = psutil.Process(pid)
    for child in proc.children(recursive=True):
        try:
            child.terminate()
        except Exception:
            pass
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except Exception:
        proc.kill()


def stop_service_detailed(settings: Settings,
                          timeout: float = 8.0) -> dict:
    """Stop the service, by state-file PID or port-owner fallback.

    Returns {ok, was_running, pid, error}: ok only when the health
    probe confirms the service is down (or it was never up), so the
    panel can tell the user the truth instead of failing silently.
    A missing/stale state file no longer strands a live service:
    the listening port's OwningProcess is checked and terminated
    only if it verifies as a FastMesh ``--service`` process.
    """
    state = read_state(settings) or {}
    pid = state.get("pid") if isinstance(state.get("pid"), int) else None
    was_running = probe_health(settings)
    state_pid_alive = bool(pid and pid != os.getpid()
                           and pid_alive(pid))
    owners = [p for p in _port_owner_pids(settings)
              if p != os.getpid() and pid_alive(p)]
    service_owners = [p for p in owners if _looks_like_service(p)]
    if not was_running and not state_pid_alive and not service_owners:
        clear_state(settings)
        return {"ok": True, "was_running": False, "pid": None,
                "error": None}
    target: int | None = None
    if state_pid_alive:
        assert pid is not None
        if _looks_like_service(pid) and _pid_matches_state(
                pid, state.get("started_at")):
            target = pid
        elif service_owners:
            # State file points at a reused/stale PID, but the port
            # owner verifies as the real service: stop that one.
            target = service_owners[0]
        elif not _looks_like_service(pid):
            return {"ok": False, "was_running": was_running, "pid": pid,
                    "error": "状态文件里的进程不是 FastMesh 服务，未停止"}
        else:
            return {"ok": False, "was_running": was_running, "pid": pid,
                    "error": "进程启动时间与状态文件不符，未停止"}
    elif service_owners:
        target = service_owners[0]
    elif was_running:
        return {"ok": False, "was_running": True,
                "pid": owners[0] if owners else pid,
                "error": "端口在响应，但占用进程不是 FastMesh 服务，未停止"
                if owners else "找不到服务进程，但端口仍在响应"}
    killed = False
    if target is not None:
        try:
            _terminate_pid(target, timeout)
            killed = True
        except Exception as exc:
            return {"ok": False, "was_running": was_running,
                    "pid": target, "error": f"停止进程失败：{exc}"}
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not probe_health(settings, timeout=1.0) and not (
                target is not None and pid_alive(target)
                and _looks_like_service(target)):
            clear_state(settings)
            return {"ok": True, "was_running": was_running,
                    "pid": target, "error": None}
        time.sleep(0.1)
    if not probe_health(settings, timeout=1.0):
        clear_state(settings)
        return {"ok": True, "was_running": was_running, "pid": target,
                "error": None}
    return {"ok": False, "was_running": was_running, "pid": target,
            "error": "服务仍在响应，停止未生效" if killed
            else "找不到服务进程，但端口仍在响应"}


def stop_service(settings: Settings, timeout: float = 8.0) -> bool:
    return bool(stop_service_detailed(settings, timeout=timeout)["ok"])


def start_service_detailed(settings: Settings,
                           timeout: float = 30.0) -> dict:
    """Start the service and verify it answers. {ok, pid, error}."""
    if probe_health(settings):
        return {"ok": True, "pid": service_pid(settings),
                "already_running": True, "error": None}
    try:
        start_service(settings)
    except Exception as exc:
        return {"ok": False, "pid": None, "error": f"启动失败：{exc}"}
    if not wait_healthy(settings, timeout=timeout):
        return {"ok": False, "pid": service_pid(settings),
                "error": "服务启动后无响应"}
    return {"ok": True, "pid": service_pid(settings),
            "already_running": False, "error": None}


def restart_service_detailed(settings: Settings) -> dict:
    """Stop then start, verifying the new process really replaced
    the old one (new PID). If stopping fails, do not spawn a second
    service that cannot bind while the old one keeps running."""
    old_pid = service_pid(settings)
    stopped = stop_service_detailed(settings)
    if not stopped["ok"]:
        return {"ok": False, "pid": old_pid, "old_pid": old_pid,
                "error": stopped["error"] or "停止旧服务失败"}
    started = start_service_detailed(settings)
    if not started["ok"]:
        return {"ok": False, "pid": started.get("pid"),
                "old_pid": old_pid, "error": started["error"]}
    new_pid = started.get("pid")
    if stopped["was_running"] and old_pid and new_pid == old_pid:
        return {"ok": False, "pid": new_pid, "old_pid": old_pid,
                "error": "旧服务进程仍在运行，重启未生效"}
    return {"ok": True, "pid": new_pid, "old_pid": old_pid,
            "error": None}


class ServiceWatchdog:
    """Tray-side revival policy (2026-12-16 silent-death fix).

    The service once died/hung after logon autostart with no log
    line, and the tray only probed status — it never revived it,
    so 8001 stayed dead until a manual schtasks run.  The tray now
    feeds every status probe here: while the service is *expected*
    to run (not manually stopped), consecutive failed probes past
    ``fail_threshold`` trigger a restart, with backoff between
    attempts and a cap so a persistently broken service does not
    restart-loop forever.  Pure logic, clock injected for tests.
    """

    def __init__(self, fail_threshold: int = 3,
                 backoffs: tuple = (5.0, 15.0, 30.0, 60.0),
                 max_attempts: int = 5, window: float = 600.0,
                 retry_interval: float = 300.0):
        self.expected = True
        self.fail_threshold = fail_threshold
        self.backoffs = backoffs
        self.max_attempts = max_attempts
        self.window = window
        # After giving up, retry at this low frequency instead of
        # never: at logon the overlay address may simply not be
        # ready yet, and it becomes ready minutes later.
        self.retry_interval = retry_interval
        self._failures = 0
        self._attempts: list[float] = []
        self._next_at = 0.0
        self.gave_up = False

    def set_expected(self, expected: bool) -> None:
        self.expected = expected
        self._failures = 0
        if expected:
            self.gave_up = False
            self._attempts.clear()
            self._next_at = 0.0

    def observe(self, running: bool, now: float) -> bool:
        """Feed one probe result; True means restart the service now."""
        if running:
            self._failures = 0
            self._attempts.clear()
            self.gave_up = False
            return False
        if not self.expected:
            return False
        if self.gave_up:
            if now < self._next_at:
                return False
            # Low-frequency retry window: re-arm a fresh round.
            self.gave_up = False
            self._attempts.clear()
            self._failures = 0
        self._failures += 1
        if self._failures < self.fail_threshold or now < self._next_at:
            return False
        self._attempts = [t for t in self._attempts
                           if now - t < self.window]
        if len(self._attempts) >= self.max_attempts:
            self.gave_up = True
            self._next_at = now + self.retry_interval
            self._failures = 0
            return False
        idx = min(len(self._attempts), len(self.backoffs) - 1)
        self._next_at = now + self.backoffs[idx]
        self._attempts.append(now)
        self._failures = 0
        return True


def wait_healthy(settings: Settings, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if probe_health(settings, timeout=2.0):
            return True
        time.sleep(0.1)
    return False


# -------------------------------------------------------------------- config

def _config_file(settings: Settings) -> Path:
    if settings.config_path:
        return settings.config_path
    return settings.data_dir / "config.json"


def save_config(settings: Settings, updates: dict) -> Path:
    """Merge updates into the JSON config file atomically, keeping
    unknown keys intact (removed credential keys are dropped so
    old installs migrate clean on the next panel save)."""
    path = _config_file(settings)
    raw: dict = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                raw = loaded
        except ValueError:
            raw = {}
    for key in ("token", "token_file", "legacy_token_mode"):
        raw.pop(key, None)
    raw.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = atomic_tmp(path)
    tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(path)
    settings.config_path = path
    return path



def validate_allowed_ips(text: str) -> list[str]:
    """Parse the GUI's allowed-IP list (one per line or comma/space
    separated). Raises ValueError with the offending entry."""
    entries = [e.strip() for chunk in text.replace(",", "\n").splitlines()
               for e in chunk.split() if e.strip()]
    import ipaddress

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


def format_uptime(seconds: float | None) -> str:
    """Human uptime for the panel: minute granularity once past the
    first minute, so the overview does not tick distractingly."""
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} 秒"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {minutes} 分"
    return f"{minutes} 分钟"


def tail_log(settings: Settings, lines: int = 200) -> str:
    path = settings.log_dir / "agent.log"
    try:
        # Logs rotate at 2MB; seek to the tail window instead of
        # reading + splitting the whole file on every panel open.
        size = path.stat().st_size
        window = 256 * 1024
        while True:
            start = max(0, size - window)
            with path.open("rb") as fh:
                fh.seek(start)
                raw = fh.read()
            text_lines = raw.decode(
                "utf-8", errors="replace").splitlines()
            if start == 0 or len(text_lines) > lines:
                break
            window *= 4
        if start > 0 and text_lines:
            text_lines = text_lines[1:]  # first line may be cut
    except OSError:
        return "（暂无日志）"
    return "\n".join(text_lines[-lines:])


def clear_logs(settings: Settings) -> dict:
    """Owner-panel: truncate agent.log (+ rotations) and the
    console logs. The service keeps its file handle; truncating
    in place is safe on Windows for append-mode writers."""
    cleared = 0
    for name in ("agent.log", "agent.log.1", "agent.log.2",
                 "agent.log.3", "service-console.log",
                 "console.log", "faulthandler.log"):
        path = settings.log_dir / name
        try:
            if path.is_file() and path.stat().st_size:
                with path.open("r+b") as fh:
                    fh.truncate(0)
                cleared += 1
        except OSError:
            pass
    return {"ok": True, "cleared": cleared}


def icon_path() -> Path | None:
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / "icon.ico")
    candidates.append(Path(__file__).resolve().parents[2] / "assets" / "icon.ico")
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "assets" / "icon.ico")
        candidates.append(exe_dir / "icon.ico")  # pre-0.11.2
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None

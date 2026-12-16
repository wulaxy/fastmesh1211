"""Configuration loading.

Precedence: environment variables > config file > safe defaults.
The default bind address is loopback only; expose the service on a
private network (for example a tailnet address) explicitly in config.
Unknown keys in old config files are ignored.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _env(env, name: str) -> str | None:
    return env.get(f"FASTMESH1211_{name}")


def _default_data_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "FastMesh1211"
    return Path.home() / ".local" / "share" / "fastmesh1211"



def _candidate_config_paths() -> list[Path]:
    paths: list[Path] = []
    env = _env(os.environ, "CONFIG")
    if env:
        paths.append(Path(env).expanduser())
    paths.append(Path.cwd() / "config.json")
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        paths.append(exe_dir / "config.json")
        # Portable layout: exe in dist/, config one level up.
        paths.append(exe_dir.parent / "config.json")
    paths.append(Path(__file__).resolve().parents[2] / "config.json")
    paths.append(_default_data_dir() / "config.json")
    # De-duplicate while preserving order.
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def find_config_path(explicit: str | Path | None = None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser()
    for path in _candidate_config_paths():
        if path.is_file():
            return path
    return None


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 8001
    allowed_ips: set[str] = field(default_factory=set)
    data_dir: Path = field(default_factory=_default_data_dir)
    log_dir: Path | None = None
    tasks_dir: Path | None = None
    # Shared exchange folder: logs/mailbox/agent interaction
    # files agents and owner pass around. Owner-configurable in
    # the panel; exposed in snapshot/agents-me.
    exchange_dir: Path | None = None
    config_path: Path | None = None
    overlay_glow: bool = True
    overlay_badge: bool = True
    # Pause the Agent when the user grabs the mouse/keyboard during
    # Agent control; resume by clicking the bubble / tray item.
    takeover_pause: bool = True
    # Let the Agent pop an allow/deny dialog to request resuming
    # while paused (bubble is invisible in remote-desktop capture).
    resume_request: bool = True
    # Panel checks GitHub Releases for a newer version on open
    # (throttled, silent on failure); never auto-downloads.
    auto_update_check: bool = True

    def __post_init__(self) -> None:
        if not str(self.data_dir).strip() or str(self.data_dir) == '.':
            self.data_dir = _default_data_dir()
        self.data_dir = Path(self.data_dir).expanduser()
        self.log_dir = Path(self.log_dir).expanduser() if self.log_dir else self.data_dir / "logs"
        self.tasks_dir = Path(self.tasks_dir).expanduser() if self.tasks_dir else self.data_dir / "tasks"
        self.exchange_dir = Path(self.exchange_dir).expanduser() if self.exchange_dir else self.data_dir / "exchange"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.exchange_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


def _resolve_path(value: str | None, base: Path) -> Path | None:
    if not value:
        return None
    path = Path(value).expanduser()
    return path if path.is_absolute() else base / path



def load_settings(
    config_path: str | Path | None = None,
    *,
    environ: dict[str, str] | None = None,
) -> Settings:
    env = os.environ if environ is None else environ
    path = find_config_path(config_path or _env(env, "CONFIG"))
    raw: dict = {}
    if path is not None and path.is_file():
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError(f"config file must contain a JSON object: {path}")
    base = path.parent if path is not None else _default_data_dir()

    allowed_raw = _env(env, "ALLOWED_IPS")
    if allowed_raw is not None:
        allowed = {item.strip() for item in allowed_raw.split(",") if item.strip()}
    else:
        allowed = set(raw.get("allowed_ips") or [])

    settings = Settings(
        host=_env(env, "HOST") or raw.get("host") or "127.0.0.1",
        port=int(_env(env, "PORT") or raw.get("port") or 8001),
        allowed_ips=allowed,
        data_dir=_resolve_path(_env(env, "DATA_DIR") or raw.get("data_dir"), base) or base,
        log_dir=_resolve_path(_env(env, "LOG_DIR") or raw.get("log_dir"), base),
        tasks_dir=_resolve_path(_env(env, "TASKS_DIR") or raw.get("tasks_dir"), base),
        exchange_dir=_resolve_path(_env(env, "EXCHANGE_DIR") or raw.get("exchange_dir"), base),
        config_path=path,
        overlay_glow=bool(raw.get('overlay_glow', True)),
        overlay_badge=bool(raw.get('overlay_badge', True)),
        takeover_pause=bool(raw.get('takeover_pause', True)),
        resume_request=bool(raw.get('resume_request', True)),
        auto_update_check=bool(raw.get('auto_update_check', True)),
    )
    return settings


def current_exchange_dir(settings: Settings) -> Path:
    """Exchange folder as currently configured. The panel (a
    separate process) may have changed it since the service
    started, so re-read the config file; create if missing."""
    path = settings.exchange_dir
    try:
        cfg = settings.config_path or find_config_path()
        if cfg is not None and Path(cfg).is_file():
            raw = json.loads(
                Path(cfg).read_text(encoding="utf-8-sig"))
            value = raw.get("exchange_dir") if isinstance(
                raw, dict) else None
            if value:
                resolved = _resolve_path(
                    str(value), Path(cfg).parent)
                if resolved is not None:
                    path = resolved
    except Exception:
        pass
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return Path(path)

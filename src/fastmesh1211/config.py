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


_LEGACY_DATA_FILES = (
    "config.json", "agents.json", "adapters.json",
    "confirmations.json", "device_pending.json", "events.jsonl",
    "events-inbox.jsonl", "gui-ops.json", "lease-control.json",
    "mailbox.json", "presence.json", "protocol.json",
    "service.json", "update-state.json", "virtual-clipboards.json",
    ".agent-active", ".control-state.json", ".ensure-service",
    ".show-window", ".resume-agent",
)
_LEGACY_DATA_DIRS = ("logs", "tasks", "hooks", "upload-sessions")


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
    paths.append(Path.cwd() / "data" / "config.json")
    paths.append(Path.cwd() / "config.json")
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # Install layout: exe + _internal + data/ + exchange/.
        paths.append(exe_dir / "data" / "config.json")
        paths.append(exe_dir / "config.json")  # legacy, migrated
        # Portable layout: exe in dist/, config one level up.
        paths.append(exe_dir.parent / "data" / "config.json")
        paths.append(exe_dir.parent / "config.json")
    paths.append(Path(__file__).resolve().parents[2] / "data" / "config.json")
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
        self._migrate_legacy_layout()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.exchange_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def _migrate_legacy_layout(self) -> None:
        """0.11.2: runtime state used to sit loose in the install
        root; it now lives in data/. Move known legacy files/dirs
        from the parent of data/ once (destination wins, never
        overwrite). Exchange stays in the install root."""
        if self.data_dir.name != "data":
            return
        root = self.data_dir.parent
        if root == self.data_dir:
            return
        import shutil
        for name in _LEGACY_DATA_FILES:
            src, dst = root / name, self.data_dir / name
            if src.is_file() and not dst.exists():
                try:
                    shutil.move(str(src), str(dst))
                except OSError:
                    pass
        for name in _LEGACY_DATA_DIRS:
            src, dst = root / name, self.data_dir / name
            if src.is_dir() and not dst.exists():
                try:
                    shutil.move(str(src), str(dst))
                except OSError:
                    pass
            elif src.is_dir() and dst.is_dir():
                # Merge leftovers (e.g. logs created before move).
                for item in list(src.iterdir()):
                    target = dst / item.name
                    if not target.exists():
                        try:
                            shutil.move(str(item), str(target))
                        except OSError:
                            pass
                try:
                    src.rmdir()
                except OSError:
                    pass
        # Config moved into data/: point at it and rewrite the
        # legacy root paths so they cannot resurrect the old layout.
        cfg = self.data_dir / "config.json"
        if cfg.is_file():
            if self.config_path is None or \
                    Path(self.config_path).parent == root:
                self.config_path = cfg
            try:
                raw = json.loads(cfg.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    changed = False
                    for key, value in (
                            ("data_dir", str(self.data_dir)),
                            ("log_dir", str(self.log_dir)),
                            ("exchange_dir", str(self.exchange_dir))):
                        if raw.get(key) != value:
                            raw[key] = value
                            changed = True
                    if changed:
                        cfg.write_text(
                            json.dumps(raw, ensure_ascii=False,
                                       indent=2) + "\n",
                            encoding="utf-8")
            except Exception:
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

    # Install root = folder holding config (or its parent when the
    # config already lives in data/). Runtime state goes in data/;
    # exchange stays beside the exe. A legacy data_dir pointing at
    # the install root itself is remapped, env override respected.
    root = base.parent if base.name == "data" else base
    env_data = _resolve_path(_env(env, "DATA_DIR"), base)
    raw_data = _resolve_path(raw.get("data_dir"), base)
    if env_data is not None:
        data_dir = env_data
    elif raw_data is not None and raw_data != root:
        data_dir = raw_data
    else:
        data_dir = root / "data"
    log_dir = _resolve_path(_env(env, "LOG_DIR") or raw.get("log_dir"), base)
    if log_dir == root / "logs":
        log_dir = data_dir / "logs"
    tasks_dir = _resolve_path(
        _env(env, "TASKS_DIR") or raw.get("tasks_dir"), base)
    if tasks_dir == root / "tasks":
        tasks_dir = data_dir / "tasks"
    exchange_dir = _resolve_path(
        _env(env, "EXCHANGE_DIR") or raw.get("exchange_dir"), base)
    if exchange_dir is None:
        exchange_dir = root / "exchange"

    settings = Settings(
        host=_env(env, "HOST") or raw.get("host") or "127.0.0.1",
        port=int(_env(env, "PORT") or raw.get("port") or 8001),
        allowed_ips=allowed,
        data_dir=data_dir,
        log_dir=log_dir,
        tasks_dir=tasks_dir,
        exchange_dir=exchange_dir,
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

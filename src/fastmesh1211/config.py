"""Configuration loading.

Precedence: environment variables > config file > safe defaults.
The default bind address is loopback only; expose the service on a
private network (for example a tailnet address) explicitly in config.
Legacy config files with host/port/token/allowed_ips keep working.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path


def _env(env, name: str) -> str | None:
    """FASTMESH1211_<name>, falling back to legacy MUSE_AGENT_<name>."""
    return env.get(f"FASTMESH1211_{name}") or env.get(f"MUSE_AGENT_{name}")


def _default_data_dir() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "FastMesh1211"
    return Path.home() / ".local" / "share" / "fastmesh1211"


def _legacy_data_dir() -> Path:
    # Pre-rename (muse-agent) data location, read as a migration fallback.
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "muse-agent"
    return Path.home() / ".local" / "share" / "muse-agent"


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
    paths.append(_legacy_data_dir() / "config.json")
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
    token: str = ""
    allowed_ips: set[str] = field(default_factory=set)
    data_dir: Path = field(default_factory=_default_data_dir)
    log_dir: Path | None = None
    tasks_dir: Path | None = None
    token_file: Path | None = None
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
    # Write admission (0.10.30): "strict" rejects writes without a
    # registered protocol task before execution; "audit" allows
    # them and records would_reject (deprecation path for existing
    # installs; removed in a future major version).
    admission_mode: str = "strict"
    # Legacy shared token state (0.10.34): "" = plaintext in config
    # (pre-multi-agent installs), "hashed" = only its SHA-256 lives
    # in agents.json, "revoked" = owner revoked it in the panel.
    # hashed/revoked must NOT auto-generate a fresh plaintext token.
    legacy_token_mode: str = ""

    def __post_init__(self) -> None:
        if not str(self.data_dir).strip() or str(self.data_dir) == '.':
            self.data_dir = _default_data_dir()
        self.data_dir = Path(self.data_dir).expanduser()
        self.log_dir = Path(self.log_dir).expanduser() if self.log_dir else self.data_dir / "logs"
        self.tasks_dir = Path(self.tasks_dir).expanduser() if self.tasks_dir else self.data_dir / "tasks"
        self.token_file = (
            Path(self.token_file).expanduser() if self.token_file else self.data_dir / "token.txt"
        )

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.tasks_dir.mkdir(parents=True, exist_ok=True)


def _resolve_path(value: str | None, base: Path) -> Path | None:
    if not value:
        return None
    path = Path(value).expanduser()
    return path if path.is_absolute() else base / path


def _admission_mode(env, raw: dict, path) -> str:
    """strict for new installs; existing config without the key
    defaults to audit so upgrades do not break old agents."""
    value = _env(env, "ADMISSION_MODE") or raw.get("admission_mode")
    if value:
        value = str(value).strip().lower()
        return value if value in ("strict", "audit") else "strict"
    return "audit" if path is not None and path.is_file() else "strict"


def load_settings(
    config_path: str | Path | None = None,
    *,
    generate_token: bool = True,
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
        token=_env(env, "TOKEN") or raw.get("token") or "",
        allowed_ips=allowed,
        data_dir=_resolve_path(_env(env, "DATA_DIR") or raw.get("data_dir"), base) or base,
        log_dir=_resolve_path(_env(env, "LOG_DIR") or raw.get("log_dir"), base),
        tasks_dir=_resolve_path(_env(env, "TASKS_DIR") or raw.get("tasks_dir"), base),
        token_file=_resolve_path(_env(env, "TOKEN_FILE") or raw.get("token_file"), base),
        config_path=path,
        overlay_glow=bool(raw.get('overlay_glow', True)),
        overlay_badge=bool(raw.get('overlay_badge', True)),
        takeover_pause=bool(raw.get('takeover_pause', True)),
        resume_request=bool(raw.get('resume_request', True)),
        auto_update_check=bool(raw.get('auto_update_check', True)),
        admission_mode=_admission_mode(env, raw, path),
        legacy_token_mode=str(raw.get("legacy_token_mode") or ""),
    )
    if settings.legacy_token_mode in ("hashed", "revoked") \
            and not _env(env, "TOKEN"):
        # Plaintext was deliberately removed; never resurrect it
        # from a stale token file or by generating a new one.
        settings.token = ""
    if not settings.token and settings.token_file and settings.token_file.is_file() \
            and settings.legacy_token_mode not in ("hashed", "revoked"):
        settings.token = settings.token_file.read_text(encoding="utf-8").strip()
    if not settings.token and generate_token \
            and settings.legacy_token_mode not in ("hashed", "revoked"):
        import secrets  # lazy: ~30ms import, only on first run
        settings.ensure_dirs()
        settings.token = secrets.token_urlsafe(32)
        settings.token_file.write_text(settings.token + "\n", encoding="utf-8")
        try:
            settings.token_file.chmod(0o600)
        except OSError:
            pass
    return settings

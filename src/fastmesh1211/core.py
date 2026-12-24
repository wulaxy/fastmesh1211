"""Process-wide settings, logging and optional platform helpers."""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from itertools import count
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import load_settings

if sys.platform == "win32":
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

def __getattr__(name: str):
    # psutil is only used by service-side modules; importing it in
    # the GUI process just slows panel startup.
    if name == "psutil":
        try:
            import psutil

            return psutil
        except Exception:  # pragma: no cover - optional dependency
            return None
    raise AttributeError(name)

settings = load_settings()
settings.ensure_dirs()

logger = logging.getLogger("fastmesh1211")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _handler = RotatingFileHandler(
        settings.log_dir / "agent.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(_handler)
    logger.propagate = False


class _ConnectionResetFilter(logging.Filter):
    """Suppress WinError 10054 asyncio callback tracebacks (240+
    identical stacks observed in service-console.log)."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not ("ConnectionResetError" in msg
                    or "WinError 10054" in msg)


def install_log_hygiene() -> None:
    """Route asyncio loop warnings into agent.log and drop the
    connection-reset stack spam instead of flooding stderr."""
    aio = logging.getLogger("asyncio")
    if not any(isinstance(f, _ConnectionResetFilter)
               for f in aio.filters):
        aio.addFilter(_ConnectionResetFilter())
    for handler in logger.handlers:
        if handler not in aio.handlers:
            aio.addHandler(handler)
    aio.propagate = False


install_log_hygiene()


def file_stamp(path: Path) -> tuple[int, int] | None:
    """Cross-process change fingerprint: nanosecond mtime + size.

    Second-level st_mtime misses two writes within the same second
    between the service and panel processes. Returns None when absent.
    """
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


_tmp_seq = count(1)


def atomic_tmp(path: Path) -> Path:
    """Process+thread+call unique temp path for atomic replace().

    A fixed ``*.json.tmp`` name lets two processes clobber each
    other's in-flight write.
    """
    return path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}."
        f"{next(_tmp_seq)}.tmp")

"""Process-wide settings, logging and optional platform helpers."""
from __future__ import annotations

import ctypes
import logging
import sys
from logging.handlers import RotatingFileHandler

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

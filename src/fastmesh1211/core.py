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

try:
    import psutil
except Exception:  # pragma: no cover - optional at import time
    psutil = None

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

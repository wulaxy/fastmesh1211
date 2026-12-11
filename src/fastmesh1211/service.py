"""Headless service mode (``--service``): the HTTP API only.

This is the original behaviour. The desktop shell spawns this as a
separate process and controls it via the state file, so the GUI can
come and go without disturbing the service.
"""
from __future__ import annotations

import ctypes
import sys

from . import __version__
from .control import clear_state, write_state
from .core import logger, settings

_mutex = None  # handle must stay referenced for the process lifetime


def _acquire_singleton() -> bool:
    global _mutex
    if sys.platform != "win32":
        return True
    try:
        _mutex = ctypes.windll.kernel32.CreateMutexW(
            None, False, f"Local\\FastMesh1211-{settings.port}-singleton")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return False
    except Exception:
        _mutex = None
    return True


def run_service() -> int:
    settings.ensure_dirs()
    if sys.stdout is None or sys.stderr is None:
        console = open(settings.log_dir / "console.log", "a",
                       encoding="utf-8", buffering=1)
        sys.stdout = console
        sys.stderr = console
    if not _acquire_singleton():
        logger.error("another FastMesh1211 service is already running; exiting")
        return 0
    from .app import app

    write_state(settings, mode="service")
    logger.info(
        "FastMesh1211 %s starting on %s:%d allowed_ips=%s",
        __version__, settings.host, settings.port,
        sorted(settings.allowed_ips))
    import uvicorn

    try:
        # timeout_keep_alive: uvicorn's 5s default closes pooled
        # connections while a large response is still trickling
        # through a slow tunnel, breaking the client's next request.
        uvicorn.run(app, host=settings.host, port=settings.port,
                    log_level="info", access_log=False,
                    timeout_keep_alive=120)
    finally:
        import os

        clear_state(settings, pid=os.getpid())
    return 0

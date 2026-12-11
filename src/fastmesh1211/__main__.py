"""Console entry point: python -m fastmesh1211 / fastmesh1211."""
from __future__ import annotations

import ctypes
import sys

from . import __version__
from .app import app
from .core import logger, settings


def main() -> None:
    settings.ensure_dirs()
    if sys.stdout is None or sys.stderr is None:
        console = open(settings.log_dir / "console.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = console
        sys.stderr = console
    mutex = None
    if sys.platform == "win32":
        try:
            mutex = ctypes.windll.kernel32.CreateMutexW(
                None, False, f"Local\\FastMesh1211-{settings.port}-singleton"
            )
            if ctypes.windll.kernel32.GetLastError() == 183:
                logger.error("another FastMesh1211 instance is already running; exiting")
                return
        except Exception:
            mutex = None
    import uvicorn

    logger.info(
        "FastMesh1211 %s starting on %s:%d allowed_ips=%s",
        __version__,
        settings.host,
        settings.port,
        sorted(settings.allowed_ips),
    )
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()

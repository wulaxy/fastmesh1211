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
    mutex = None  # noqa: F841 - handle must stay referenced (singleton)
    if sys.platform == "win32":
        try:
            mutex = ctypes.windll.kernel32.CreateMutexW(
                None, False, f"Local\\FastMesh1211-{settings.port}-singleton"
            )
            if ctypes.windll.kernel32.GetLastError() == 183:
                logger.error("another FastMesh1211 instance is already running; exiting")
                return
        except Exception:
            mutex = None  # noqa: F841 - handle must stay referenced (singleton)
    import uvicorn

    logger.info(
        "FastMesh1211 %s starting on %s:%d allowed_ips=%s",
        __version__,
        settings.host,
        settings.port,
        sorted(settings.allowed_ips),
    )
    # timeout_keep_alive: uvicorn's 5s default closes pooled connections
    # while a large response is still trickling through a slow tunnel,
    # which then breaks the client's next request.
    uvicorn.run(app, host=settings.host, port=settings.port,
                log_level="info", access_log=False,
                timeout_keep_alive=120)


if __name__ == "__main__":
    main()

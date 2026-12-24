"""Headless service mode (``--service``): the HTTP API plus the
activity overlay.

The desktop shell spawns this as a separate process and controls it
via the state file, so the GUI can come and go without disturbing the
service.  The bubble/hooks live here (not in the GUI) because
this process owns request state and the user-takeover lock: the
bubble is visible exactly while the service runs, and the lock gate
and the physical-input hooks share one activity manager.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time

from . import __version__
from .control import (
    RESUME_FLAG,
    clear_state,
    flag_value,
    write_control_state,
    write_state,
)
from .core import file_stamp, logger, settings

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


def _start_activity_runtime():
    """Overlay + hooks + cross-process glue (panel settings reload,
    tray resume flag, control-state file for the tray menu).

    Returns a stop callable.  Never raises: the API must come up
    even if the overlay cannot (non-interactive session, etc.)."""
    from .activity import manager
    from .config import find_config_path, load_settings

    manager.set_takeover_enabled(settings.takeover_pause)
    manager.set_resume_request_enabled(settings.resume_request)
    last_written: dict = {}

    def publish_state(_mgr=None) -> None:
        state = manager.control_state()
        state["updated_at"] = time.time()
        key = (state["state"], state["locked_since"],
               state["takeover_pause_enabled"])
        if last_written.get("key") != key:
            last_written["key"] = key
            write_control_state(settings, state)

    manager.add_listener(publish_state)
    publish_state()

    def on_user_takeover() -> None:
        logger.info("user grabbed mouse/keyboard; Agent paused "
                    "until bubble/tray resume")

        def release() -> None:
            from . import win_input

            win_input.release_all_buttons()

        threading.Thread(target=release, daemon=True).start()

    manager.on_user_takeover = on_user_takeover

    overlay = None
    try:
        from .overlay import Overlay

        overlay = Overlay(
            manager,
            settings_getter=lambda: (settings.overlay_glow,
                                     settings.overlay_badge),
            log=logger.info)
        overlay.start()
    except Exception:
        logger.exception("overlay failed to start; API continues")

    stop_event = threading.Event()

    def poll() -> None:
        config_mtime = None
        last_publish = 0.0
        config_path = find_config_path()
        while True:
            # 0.5s cadence only while locked (tray-resume flag
            # latency); 1s otherwise.  This thread runs for the
            # service's whole life, so idle wakeups matter.
            if stop_event.wait(0.5 if manager.is_locked() else 1.0):
                break
            try:
                # Panel toggles land in the config file; pick them up
                # live instead of requiring a service restart.
                if config_path is None or not config_path.is_file():
                    config_path = find_config_path()
                path = config_path
                mtime = file_stamp(path) if path else None
                if mtime != config_mtime:
                    config_mtime = mtime
                    fresh = load_settings()
                    settings.overlay_glow = fresh.overlay_glow
                    settings.overlay_badge = fresh.overlay_badge
                    settings.takeover_pause = fresh.takeover_pause
                    settings.resume_request = fresh.resume_request
                    manager.set_takeover_enabled(fresh.takeover_pause)
                    manager.set_resume_request_enabled(
                        fresh.resume_request)
                    if overlay is not None:
                        overlay.wake()  # glow/badge toggles apply now
                # Tray "让 Agent 继续" fallback (bubble hidden etc.).
                if manager.is_locked():
                    resume_at = flag_value(settings, RESUME_FLAG)
                    locked_since = manager.lock_since_wall or 0.0
                    if resume_at > locked_since:
                        logger.info("resume requested from tray")
                        manager.request_resume()
                # Heartbeat so the tray can tell a live lock state
                # from a stale file left by a dead service (tray
                # freshness window is 10s; 4s keeps a wide margin
                # while halving idle file writes).
                if time.time() - last_publish > 4.0:
                    last_publish = time.time()
                    state = manager.control_state()
                    state["updated_at"] = last_publish
                    write_control_state(settings, state)
            except Exception:
                logger.exception("activity runtime poll failed")

    thread = threading.Thread(target=poll, name="fastmesh-activity",
                              daemon=True)
    thread.start()

    def stop() -> None:
        stop_event.set()
        if overlay is not None:
            overlay.stop()
        write_control_state(settings, {
            "ok": True, "state": "stopped", "locked": False,
            "locked_since": None, "updated_at": time.time(),
        })

    return stop


def _nodelay_http_protocol():
    """h11 protocol with TCP_NODELAY on every accepted socket.

    Measured on the relay tunnel (RTT ~330ms): uvicorn writes the
    response headers, body and end-of-message as separate
    transport.write() calls.  For a small response the header segment
    goes out alone and Nagle then holds the body until the client's
    ACK comes back — a whole extra round trip (small responses
    ~660ms vs ~330ms once headers+body fill an MSS; gzip making a
    response *smaller* made it slower, which pinned the cause).
    NODELAY sends body right behind headers in the same flight.
    """
    import socket

    from uvicorn.protocols.http.h11_impl import H11Protocol

    class NoDelayH11Protocol(H11Protocol):
        def connection_made(self, transport):  # type: ignore[override]
            sock = transport.get_extra_info("socket")
            if sock is not None:
                try:
                    sock.setsockopt(socket.IPPROTO_TCP,
                                    socket.TCP_NODELAY, 1)
                except OSError:
                    pass
            super().connection_made(transport)

    return NoDelayH11Protocol


def _install_crash_logging() -> None:
    """2026-12-16: the service died after autostart with zero log
    lines.  Make every death leave a reason: faulthandler for hard
    crashes, excepthooks for Python errors, and run_service logs
    how uvicorn exited (bind failure returns/raises quietly)."""
    import faulthandler

    try:
        fh = open(settings.log_dir / "faulthandler.log", "a",
                  encoding="utf-8", buffering=1)
        faulthandler.enable(file=fh)
    except Exception:
        pass

    def excepthook(exc_type, exc, tb):
        logger.error("service uncaught exception",
                     exc_info=(exc_type, exc, tb))

    sys.excepthook = excepthook

    def thread_hook(args):
        logger.error("service thread %s uncaught exception",
                     args.thread.name if args.thread else "?",
                     exc_info=(args.exc_type, args.exc_value,
                               args.exc_traceback))

    threading.excepthook = thread_hook


def run_service() -> int:
    settings.ensure_dirs()
    _install_crash_logging()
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
    stop_activity = _start_activity_runtime()
    import uvicorn

    rc = 0
    try:
        # timeout_keep_alive: uvicorn's 5s default closes pooled
        # connections while a large response is still trickling
        # through a slow tunnel, breaking the client's next request.
        uvicorn.run(app, host=settings.host, port=settings.port,
                    log_level="info", access_log=False,
                    timeout_keep_alive=120, http=_nodelay_http_protocol())
        # Reaching here without serving means uvicorn gave up
        # (e.g. could not bind: port held / address not ready).
        logger.error("service exiting: uvicorn returned "
                     "(bind failure or shutdown)")
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
        logger.error("service exiting: SystemExit code=%r", exc.code)
    except BaseException:
        rc = 1
        logger.exception("service exiting: unhandled exception")
    finally:
        import os

        stop_activity()
        clear_state(settings, pid=os.getpid())
        logger.info("service stopped rc=%d", rc)
    return rc

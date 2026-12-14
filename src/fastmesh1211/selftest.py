"""Build smoke test: ``fastmesh1211 --selftest [result.json]``.

The exe has shipped broken twice because a lazily-imported dependency
was missing from the PyInstaller bundle (pywebview once, PIL once) and
nothing noticed until the user clicked. This mode imports every
lazily-imported dependency and exercises the ones that can fail at
runtime (PIL codecs), without opening a window, starting the service,
or touching the user's config/token. Run it right after packaging:

    dist\\FastMesh.exe --selftest selftest.json

Exit code 0 means every check passed. The exe has no console, so the
JSON result file (or the exit code) is the report.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from . import __version__


def _check_pil() -> str:
    # Screenshot + overlay imports, plus real JPEG/PNG encode: a bundle
    # can contain PIL itself yet miss the codec plugins.
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont  # noqa: F401

    img = Image.frombytes("RGB", (4, 4), bytes(4 * 4 * 4), "raw", "BGRX")
    for fmt in ("JPEG", "PNG"):
        buf = io.BytesIO()
        img.save(buf, format=fmt)
        if not buf.getvalue():
            raise RuntimeError(f"PIL {fmt} encode produced no bytes")
    return "PIL import + JPEG/PNG encode ok"


def _check_overlay() -> str:
    # Bubble rendering + activity state machine: PIL font/draw path
    # the always-visible bubble depends on.
    from .activity import classify
    from .overlay import (
        DOT_BLUE,
        GLOW,
        GLOW_SOFT,
        _compose_badge,
        _render_badge,
        _render_halo,
    )

    img = _render_badge("Agent 等待操作", DOT_BLUE, idle=True)
    if img.size[0] < 100 or img.size[1] != 38:
        raise RuntimeError(f"badge render wrong size: {img.size}")
    halo = _render_halo(img.size[0], img.size[1], GLOW, GLOW_SOFT)
    frame = _compose_badge(img, halo, 200)
    if len(frame) != halo.size[0] * halo.size[1] * 4:
        raise RuntimeError("badge halo compose wrong size")
    spec = classify("POST", "/gui/click")
    if spec is None or spec.kind != "agent_takeover":
        raise RuntimeError("activity classification broken")
    return "overlay badge render + activity manager ok"


def _check_mss() -> str:
    import mss  # noqa: F401

    return "mss import ok"


def _check_webview() -> str:
    if sys.platform != "win32":
        return "skipped (not Windows)"
    import webview  # noqa: F401
    import webview.platforms.winforms  # noqa: F401

    return "pywebview + winforms backend import ok"


def _check_uia() -> str:
    if sys.platform != "win32":
        return "skipped (not Windows)"
    import comtypes  # noqa: F401
    import uiautomation  # noqa: F401

    return "uiautomation + comtypes import ok"


def _check_service_imports() -> str:
    # Importing the service module pulls in FastAPI/uvicorn and every
    # router; it must not start anything or read user config.
    from . import service  # noqa: F401

    return "service module import ok"


def _check_events() -> str:
    # Event bus + adapters + panel 监听 page wiring.
    import tempfile

    from . import adapters
    from .desktop import PANEL_HTML
    from .events import EventBus

    with tempfile.TemporaryDirectory() as tmp:
        bus = EventBus(data_dir=Path(tmp))
        event = bus.ingest({"source": "trae-cn",
                            "type": "trae.task_stop", "payload": {}})
        if bus.query(type="trae.task_stop")[0]["id"] != event["id"]:
            raise RuntimeError("event bus query broken")
    if "trae-cn" not in adapters.ADAPTERS:
        raise RuntimeError("trae-cn adapter not registered")
    if "page-listeners" not in PANEL_HTML:
        raise RuntimeError("panel listeners page missing")
    return "event bus + trae-cn adapter + panel page ok"


def _check_update() -> str:
    # Update check is lazily imported on panel click; a bundle
    # missing it would only fail when the user checks for updates.
    from . import update
    from .desktop import PANEL_HTML

    if update.parse_version("v0.10.26") != (0, 10, 26):
        raise RuntimeError("update version parsing broken")
    if "upd-banner" not in PANEL_HTML:
        raise RuntimeError("panel update banner missing")
    return "update check module + panel banner ok"


def _check_roundtrip() -> str:
    # 0.10.27: snapshot/sequence routes, epoch, exec dedupe keys.
    from . import snapshot, tasks
    from .activity import ActivityManager, classify

    if classify("POST", "/gui/sequence") is None:
        raise RuntimeError("sequence classification missing")
    if not hasattr(snapshot, "snapshot"):
        raise RuntimeError("snapshot route missing")
    mgr = ActivityManager()
    mgr.begin_request("POST", "/gui/click")
    if not mgr.note_physical_input("click") or mgr.epoch != 1:
        raise RuntimeError("takeover epoch broken")
    req = tasks.ExecRequest(program="x", request_id="selftest-1")
    if tasks._payload_hash(req) != tasks._payload_hash(
            tasks.ExecRequest(program="x", request_id="other")):
        raise RuntimeError("exec payload hash not stable")
    # 0.10.28: wait route, lifecycle registry, MCP core grouping.
    from . import lifecycle, mcp_server, waitcond

    if classify("POST", "/wait") is None:
        raise RuntimeError("wait classification missing")
    if not hasattr(waitcond, "wait_for"):
        raise RuntimeError("condition wait missing")
    if lifecycle.payload_hash("sequence", {"ops": []}) != \
            lifecycle.payload_hash("sequence", {"ops": []}):
        raise RuntimeError("gui payload hash not stable")
    if "snapshot" not in mcp_server.CORE_TOOLS or \
            "adapters" in mcp_server.CORE_TOOLS:
        raise RuntimeError("MCP core grouping broken")
    return "snapshot + sequence + epoch + dedupe + wait + mcp core ok"


def _check_icon() -> str:
    from .control import icon_path

    path = icon_path()
    if path is None:
        raise RuntimeError("bundled icon.ico not found")
    return f"icon found: {path.name}"


CHECKS = (
    ("pil", _check_pil),
    ("overlay", _check_overlay),
    ("mss", _check_mss),
    ("webview", _check_webview),
    ("uia", _check_uia),
    ("service", _check_service_imports),
    ("events", _check_events),
    ("update", _check_update),
    ("roundtrip", _check_roundtrip),
    ("icon", _check_icon),
)


def run_selftest() -> dict:
    results = {}
    for name, check in CHECKS:
        try:
            results[name] = {"ok": True, "detail": check()}
        except Exception as exc:  # report, never crash the smoke test
            results[name] = {"ok": False,
                             "detail": f"{type(exc).__name__}: {exc}"}
    return {
        "version": __version__,
        "frozen": bool(getattr(sys, "frozen", False)),
        "ok": all(r["ok"] for r in results.values()),
        "checks": results,
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    # Optional positional arg after --selftest: where to write the JSON.
    out = None
    if "--selftest" in args:
        rest = args[args.index("--selftest") + 1:]
        if rest:
            out = rest[0]
    report = run_selftest()
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1

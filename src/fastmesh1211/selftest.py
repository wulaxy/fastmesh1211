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


def _check_icon() -> str:
    from .control import icon_path

    path = icon_path()
    if path is None:
        raise RuntimeError("bundled icon.ico not found")
    return f"icon found: {path.name}"


CHECKS = (
    ("pil", _check_pil),
    ("mss", _check_mss),
    ("webview", _check_webview),
    ("uia", _check_uia),
    ("service", _check_service_imports),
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

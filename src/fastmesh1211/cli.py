"""Command-line interface: fastmesh1211-client <command> ..."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .client import FastMesh1211Client, FastMesh1211Error


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fastmesh1211-client", description="Control a FastMesh1211 service")
    parser.add_argument("--url", help="base URL (default: FASTMESH1211_URL / legacy MUSE_AGENT_URL or http://127.0.0.1:8001)")
    parser.add_argument("--token", help="API token (prefer FASTMESH1211_TOKEN / legacy MUSE_AGENT_TOKEN / token file)")
    parser.add_argument("--proxy", help="proxy URL for tunnelled setups; empty string disables proxies")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health"); sub.add_parser("state"); sub.add_parser("windows")
    sub.add_parser("screen"); sub.add_parser("system")
    p = sub.add_parser("focus"); p.add_argument("--hwnd", type=int); p.add_argument("--title"); p.add_argument("--process")
    p = sub.add_parser("click"); p.add_argument("x", type=int); p.add_argument("y", type=int)
    p.add_argument("--button", default="left"); p.add_argument("--clicks", type=int, default=1)
    p = sub.add_parser("type"); p.add_argument("text")
    p = sub.add_parser("key"); p.add_argument("keys", nargs="+")
    p = sub.add_parser("launch"); p.add_argument("program"); p.add_argument("--wait-title"); p.add_argument("--timeout", type=float, default=15)
    p = sub.add_parser("screenshot"); p.add_argument("output")
    p.add_argument("--format", default="jpeg"); p.add_argument("--quality", type=int, default=80)
    p.add_argument("--max-width", type=int); p.add_argument("--monitor", type=int, default=1)
    p = sub.add_parser("exec"); p.add_argument("program"); p.add_argument("args", nargs="*")
    args = parser.parse_args(argv)
    client = FastMesh1211Client(args.url, args.token, proxy=args.proxy)
    try:
        if args.command == "health": _print(client.health())
        elif args.command == "state": _print(client.state())
        elif args.command == "windows": _print(client.windows())
        elif args.command == "screen": _print(client.screen())
        elif args.command == "system": _print(client.system())
        elif args.command == "focus":
            _print(client.focus(hwnd=args.hwnd, title_contains=args.title, process=args.process))
        elif args.command == "click": _print(client.click(args.x, args.y, args.button, args.clicks))
        elif args.command == "type": _print(client.type_text(args.text))
        elif args.command == "key": _print(client.key(*args.keys))
        elif args.command == "launch":
            _print(client.launch(args.program, wait_title_contains=args.wait_title, timeout=args.timeout))
        elif args.command == "screenshot":
            data = client.screenshot(format=args.format, quality=args.quality, max_width=args.max_width, monitor=args.monitor)
            Path(args.output).write_bytes(data)
            print(f"saved {args.output} ({len(data)} bytes)")
        elif args.command == "exec": _print(client.exec(args.program, args.args))
    except FastMesh1211Error as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

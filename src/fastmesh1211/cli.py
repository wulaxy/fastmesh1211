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
    parser.add_argument("--agent-id", help="your agent id (default: FASTMESH1211_AGENT_ID); must match your token")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health"); sub.add_parser("state"); sub.add_parser("windows")
    sub.add_parser("screen"); sub.add_parser("system")
    sub.add_parser("whoami"); sub.add_parser("agents")
    sub.add_parser("gui-lease"); sub.add_parser("release-gui-lease")
    p = sub.add_parser("focus"); p.add_argument("--hwnd", type=int); p.add_argument("--title"); p.add_argument("--process")
    p = sub.add_parser("click"); p.add_argument("x", type=int); p.add_argument("y", type=int)
    p.add_argument("--button", default="left"); p.add_argument("--clicks", type=int, default=1)
    p = sub.add_parser("type"); p.add_argument("text")
    p = sub.add_parser("key"); p.add_argument("keys", nargs="+")
    p = sub.add_parser("launch"); p.add_argument("program"); p.add_argument("--wait-title"); p.add_argument("--timeout", type=float, default=15)
    p = sub.add_parser("screenshot"); p.add_argument("output")
    p.add_argument("--format", default="jpeg"); p.add_argument("--quality", type=int)
    p.add_argument("--detail", choices=["standard", "high"])
    p.add_argument("--max-width", type=int); p.add_argument("--monitor", type=int, default=1)
    p = sub.add_parser("exec"); p.add_argument("program"); p.add_argument("args", nargs="*")
    p.add_argument("--stream", action="store_true", help="stream output live (NDJSON events)")
    p.add_argument("--timeout", type=int, default=300)
    p = sub.add_parser("elements")
    p.add_argument("--hwnd", type=int); p.add_argument("--title"); p.add_argument("--process")
    p.add_argument("--max-depth", type=int, default=6)
    p.add_argument("--max-elements", type=int, default=500)
    p.add_argument("--name"); p.add_argument("--automation-id"); p.add_argument("--control-type")
    for _cmd in ("element-click", "element-focus"):
        p = sub.add_parser(_cmd)
        p.add_argument("--hwnd", type=int); p.add_argument("--title"); p.add_argument("--process")
        p.add_argument("--name"); p.add_argument("--name-contains", action="store_true")
        p.add_argument("--automation-id"); p.add_argument("--control-type")
    p = sub.add_parser("upload"); p.add_argument("local"); p.add_argument("remote")
    p.add_argument("--chunk-size", type=int, default=256 * 1024)
    p = sub.add_parser("download"); p.add_argument("remote"); p.add_argument("local")
    p = sub.add_parser("stat"); p.add_argument("path"); p.add_argument("--sha256", action="store_true")
    args = parser.parse_args(argv)
    client = FastMesh1211Client(args.url, args.token, proxy=args.proxy, agent_id=args.agent_id)
    try:
        if args.command == "health": _print(client.health())
        elif args.command == "state": _print(client.state())
        elif args.command == "windows": _print(client.windows())
        elif args.command == "screen": _print(client.screen())
        elif args.command == "system": _print(client.system())
        elif args.command == "whoami": _print(client.agent_me())
        elif args.command == "agents": _print(client.agents())
        elif args.command == "gui-lease": _print(client.gui_lease())
        elif args.command == "release-gui-lease": _print(client.release_gui_lease())
        elif args.command == "focus":
            _print(client.focus(hwnd=args.hwnd, title_contains=args.title, process=args.process))
        elif args.command == "click": _print(client.click(args.x, args.y, args.button, args.clicks))
        elif args.command == "type": _print(client.type_text(args.text))
        elif args.command == "key": _print(client.key(*args.keys))
        elif args.command == "launch":
            _print(client.launch(args.program, wait_title_contains=args.wait_title, timeout=args.timeout))
        elif args.command == "screenshot":
            data = client.screenshot(format=args.format, detail=args.detail, quality=args.quality, max_width=args.max_width, monitor=args.monitor)
            Path(args.output).write_bytes(data)
            print(f"saved {args.output} ({len(data)} bytes)")
        elif args.command == "exec":
            if args.stream:
                exit_code = 0
                for event in client.exec_stream(args.program, args.args,
                                                timeout=args.timeout):
                    if event["type"] in ("stdout", "stderr"):
                        print(event["line"], flush=True,
                              file=sys.stderr if event["type"] == "stderr" else sys.stdout)
                    elif event["type"] == "exit":
                        exit_code = event["returncode"] or 0
                        if event.get("error"):
                            print(event["error"], file=sys.stderr)
                return exit_code
            _print(client.exec(args.program, args.args, timeout=args.timeout))
        elif args.command == "elements":
            _print(client.elements(hwnd=args.hwnd, title_contains=args.title,
                                   process=args.process, max_depth=args.max_depth,
                                   max_elements=args.max_elements, name=args.name,
                                   automation_id=args.automation_id,
                                   control_type=args.control_type))
        elif args.command in ("element-click", "element-focus"):
            criteria = {"hwnd": args.hwnd, "title_contains": args.title,
                        "process": args.process, "name": args.name,
                        "name_contains": args.name_contains,
                        "automation_id": args.automation_id,
                        "control_type": args.control_type}
            fn = client.element_click if args.command == "element-click" else client.element_focus
            _print(fn(**criteria))
        elif args.command == "upload":
            _print(client.upload_resumable(args.local, args.remote,
                                           chunk_size=args.chunk_size))
        elif args.command == "download":
            _print(client.download_resumable(args.remote, args.local))
        elif args.command == "stat":
            _print(client.file_stat(args.path, sha256=args.sha256))
    except FastMesh1211Error as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

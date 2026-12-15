"""Merge FastMesh MCP entry into an agent config JSON.
Never overwrites other servers; token stays in env, not the file
(unless the owner edits it in themselves)."""
import argparse
import json
from pathlib import Path

ENTRY = {"command": "fastmesh1211-mcp",
         "env": {"FASTMESH1211_URL": "${FASTMESH1211_URL}",
                 "FASTMESH1211_AGENT_ID": "${FASTMESH1211_AGENT_ID}",
                 "FASTMESH1211_TOKEN": "${FASTMESH1211_TOKEN}"}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    args = ap.parse_args()
    path = Path(args.config)
    data = json.loads(path.read_text(encoding="utf-8")) \
        if path.is_file() else {}
    servers = data.setdefault("mcpServers", {})
    if args.check:
        print("installed" if "fastmesh1211" in servers else "absent")
        return 0 if "fastmesh1211" in servers else 1
    if args.uninstall:
        servers.pop("fastmesh1211", None)
    else:
        servers["fastmesh1211"] = ENTRY
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print("uninstalled" if args.uninstall else "installed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

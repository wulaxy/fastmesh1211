"""Merge FastMesh MCP entry into an agent config JSON.
Never overwrites other servers. No secrets exist: device
binding is the only auth, config is just URL + agent id."""
import argparse
import json
from pathlib import Path

def entry(tools: str) -> dict:
    return {"command": "fastmesh1211-mcp",
            "env": {"FASTMESH1211_URL": "${FASTMESH1211_URL}",
                    "FASTMESH1211_AGENT_ID":
                        "${FASTMESH1211_AGENT_ID}",
                    "FASTMESH1211_MCP_TOOLS": tools}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--tools", default="gui",
                    help="module set the owner granted at binding:"
                         " gui|gui+shell|gui+fs|gui+shell+fs")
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
        servers["fastmesh1211"] = entry(args.tools)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print("uninstalled" if args.uninstall else "installed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

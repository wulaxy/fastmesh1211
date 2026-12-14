# FastMesh AgentKit — start here

1. Read `AGENTS.md` (routing), then the matching skill in `skills/`.
2. Owner supplies `FASTMESH1211_URL` + `FASTMESH1211_TOKEN` via env
   (not in this package; never commit or echo the token).
3. Optional: `python install.py --config <mcp-config.json>` merges
   the FastMesh MCP server entry without overwriting other servers.
   `--check` verifies, `--uninstall` removes only our entry.
4. First calls: `health`, then `protocol_task` start per request.

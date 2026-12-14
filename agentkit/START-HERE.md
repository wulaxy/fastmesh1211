# FastMesh AgentKit — start here

1. Read `AGENTS.md` (routing), then the matching skill in `skills/`.
2. Owner supplies `FASTMESH1211_URL` + `FASTMESH1211_TOKEN` via env
   (not in this package; never commit or echo the token).
3. Optional: `python install.py --config <mcp-config.json>` merges
   the FastMesh MCP server entry without overwriting other servers.
   `--check` verifies, `--uninstall` removes only our entry.
4. First calls: `health`. Small ops use `intent` lanes: L1
   (open_app_and_wait/focus_window/wait_for/observe_readonly)
   needs no task ceremony; L2/L3 and generic writes need
   `protocol_task` start per request (strict admission rejects
   unregistered writes; L3 needs owner panel confirmation). Delegating to
   a sub-agent: pass your task_id; it starts a subtask with
   `parent_task_id` + `claimed_actor_id`, completes it, then you
   complete the parent. Python SDK: `task_scope()`/`subtask()`
   context managers auto-inject task + request_id.

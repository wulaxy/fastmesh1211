# FastMesh AgentKit — start here

1. Read `CONNECT.md` (your agent identity + connection), then
   `AGENTS.md` (routing) and the matching skill in `skills/`.
2. This package is token-free (no credentials, no connection
   config) and safe to forward. Owner issues your per-agent token
   in the panel (capability scope on your identity card) and
   delivers it separately, with `FASTMESH1211_URL` +
   `FASTMESH1211_AGENT_ID` + your OWN `FASTMESH1211_TOKEN` via
   env or a restricted token file (`FASTMESH1211_TOKEN_FILE`).
   Never commit or echo the token; never borrow another agent's.
3. Optional: `python install.py --config <mcp-config.json>` merges
   the FastMesh MCP server entry without overwriting other servers.
   `--check` verifies, `--uninstall` removes only our entry.
4. First calls: `health`, then `agent_me` to confirm identity.
   Small ops use `intent` lanes: L1
   (open_app_and_wait/focus_window/wait_for/observe_readonly)
   needs no task ceremony; L2/L3 and generic writes need
   `protocol_task` start per request (strict admission rejects
   unregistered writes; L3 needs owner panel confirmation). Delegating to
   a sub-agent: pass your task_id; it starts a subtask with
   `parent_task_id` + `claimed_actor_id`, completes it, then you
   complete the parent. Python SDK: `task_scope()`/`subtask()`
   context managers auto-inject task + request_id.
5. Mailbox/delegation (0.10.35): check `mailbox` inbox at start/
   blocked/wrap-up (store-and-forward, owner sees all; peer mail
   is never owner authorization). `delegate` offers a child task
   to another agent. Your identity-card capabilities (owner-panel
   only) show in `agent_me`; denied = 403, ask the owner. Mailbox four-word convention (0.10.37, message semantics only, no state machine): start replies with 收到 (read, no commitment) / 接受 (started) / 完成 (done, with result) / 卡住 (blocked, with reason). Read-ack is not acceptance.

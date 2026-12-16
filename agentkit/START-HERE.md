# FastMesh AgentKit — start here

1. Read `CONNECT.md` (your agent identity + connection), then
   `AGENTS.md` (routing) and the matching skill in `skills/`.
2. This package holds no secrets and no connection config;
   safe to forward. Configure `FASTMESH1211_URL` +
   `FASTMESH1211_AGENT_ID` via env. There is no credential:
   device binding is the only auth — join the same Tailscale
   tailnet, actively POST /device/register, the owner
   approves in the panel, then connect token-free as that
   agent. No manual add, no credential to receive. Unknown/pending devices can only
   register and check status.
3. Optional: `python install.py --config <mcp-config.json>` merges
   the FastMesh MCP server entry without overwriting other servers.
   `--check` verifies, `--uninstall` removes only our entry.
4. First call: `snapshot` (implies health; observe =
   snapshot include=elements,screenshot, standard screenshot
   960px q60, detail=high upgrades). `agent_me` only to
   confirm identity.
   No registration ceremony (0.10.38): every write auto-records
   an Operation server-side before execution. Small ops use
   `intent` lanes (L1/L2, no Task needed; L3 needs owner panel
   confirmation). Explicit `protocol_task` only for delegation/
   long/owner-visible work; wrong task_id is rejected, never
   downgraded. Optional `set_intent` shows on the bubble.
   Delegating to a sub-agent: register a parent task, pass
   task_id; it starts a subtask with `parent_task_id` +
   `claimed_actor_id`. Python SDK: plain writes, or optional
   `task_scope()`/`subtask()` for explicit tasks.
5. Mailbox/delegation: two daily actions send(to,body) /
   receive(ack_ids=last batch); `mailbox_unread` piggybacks on
   snapshot/response header (store-and-forward, owner sees all; peer mail
   is never owner authorization). `delegate` offers a child task
   to another agent. Your detailed-settings capabilities (owner-panel
   only) show in `agent_me`; denied = 403, ask the owner. Mailbox four-word convention (0.10.37, message semantics only, no state machine): start replies with 收到 (read, no commitment) / 接受 (started) / 完成 (done, with result) / 卡住 (blocked, with reason). Read-ack is not acceptance.
6. Exchange folder: `snapshot`/`agent_me` return `exchange_dir` (owner-configurable). Put work files in your own subfolder (build/deploy/transfer/tmp), collaboration files in `shared/` labelled for whom; never scatter into project folders, never hand-edit runtime data in the install `data/` folder. The AgentKit zip lives in the exchange folder only.

**PC exchange (create on onboarding)**: under the PC `exchange_dir`, create
your own folder `exchange/<your agent id>/` with
`build/ deploy/ transfer/ tmp/ agentkit/`: `build/` for build output,
`deploy/` for deploy scripts and logs, `transfer/` for files to/from the PC,
`tmp/` for scratch (clean up after), `agentkit/` for your copy of the kit.
Collaboration files go in `exchange/shared/`, labelled for whom. Keep your
files in your own folder; do not touch other agents' folders.

**Mailbox patrol (required after onboarding)**: check the mailbox with a
**scheduled task every 10 minutes** on your platform, plus a **lightweight script probe every 5 minutes** (checks only snapshot mailbox_unread and wakes you when there is unread mail). Each run: if the PC is online,
`receive` unread mail, ack it read, and reply as needed
(收到/接受/完成/卡住); if the PC is offline or there is no unread mail,
stay silent. Also check the mailbox once after finishing any task.
A failed probe does not prove the PC is off — distinguish PC-off from
service-down first.

**Your own exchange space (create it on onboarding)**: mirror the structure
on your own machine: `exchange/<your agent id>/` with
`build/ deploy/ transfer/ tmp/`, plus `exchange/shared/`. Keep the
unpacked AgentKit and skill sources in
`exchange/<your agent id>/agentkit/`, register skills your platform's
way, and do not scatter copies elsewhere. The PC exchange folder is the
source of truth: when a new version appears there, fetch the new kit and
overwrite yours so both sides match. Work files start in your own
exchange; files for the PC or other agents go to your subfolder in the PC
exchange, collaboration files to the PC `shared/` labelled for whom.

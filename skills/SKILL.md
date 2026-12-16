---
name: fastmesh1211
description: Operate the user's Windows PC through FastMesh1211, a private-network HTTP API (overlay VPN + FastAPI, SSH fallback). Use when the user asks you to run commands, manage files, take screenshots, or control desktop GUI on their computer.
---

# FastMesh1211 — Agent Skill (mandatory core)

FastMesh runs on the user's Windows PC inside a private overlay
network: commands, files, screenshots, GUI over HTTP. SSH is
recovery only. Details on demand:
[../docs/agent-details.md](../docs/agent-details.md) ·
[../docs/API.md](../docs/API.md) · `../AGENTS.md` routing ·
`fastmesh-{setup,desktop,host-io}` · MCP adapter.

## Connect / identity rules

Config from env only, never hard-code or echo:
`FASTMESH1211_URL` + `FASTMESH1211_AGENT_ID`. **No credential
exists**: authentication is **device binding only** — your
overlay device `POST /device/register {device_name, agent_id}`
/ SDK `register_device()`, owner approves in the panel, then
you are that agent (`auth_method=device`); `GET /device/status`
= bound/pending/rejected/unknown; unknown/pending = zero access
except register/status, rejected = stop, ask owner. Never claim
another agent's id (mismatch with your binding = 403). Same
overlay network required; reuse one keep-alive connection,
never tight-loop retry (tunnel requests take seconds).
**No health+snapshot chain**: a successful `GET /snapshot`
implies health. `/health` is only for connectivity diagnosis;
`GET /agents/me` confirms identity when needed.

## Observe in one call

`GET /snapshot` = lean windows/focus/control(epoch)/
desktop_state/lease/activity/agent/version + compact
system/capabilities + `mailbox_unread`, `exchange_dir` (shared folder for logs/mailbox/agent files, owner-configurable in panel 设置), one round trip.
GUI observe: `?include=elements,screenshot` (SDK `observe()`)
adds UIA tree + standard-tier screenshot atomically.
Screenshot tiers: **standard default 960px q60**;
`detail=high` (full-res q85) or explicit `max_width`/`quality`
(explicit always wins) only when unreadable; crop unchanged.
On demand only: `include=system_detail` (disks/top_processes),
`include=capabilities` (full flags; compact default already
lists intent lanes — no capability query in default flow),
`include=monitors`, `events=N` (default 0).
If `desktop_state.state` is `locked`/
`secure_desktop_or_unavailable`: **stop, ask the user**; never
bypass UAC/lock/elevated window (UIPI blocks input by design).
Prefer elements over coordinates; pass `expected_epoch`
(stale = 409, re-observe, never reuse old coordinates).
Verify after acting; never type blind.

## Act: no ceremony

Just express intent and act. Every controlled write
auto-creates an Operation server-side BEFORE execution
(identity + detailed-settings capability admission). Small ops:
intent lanes first — L1 open_app_and_wait/focus_window/
wait_for/observe_readonly, L2 fill_form (never submits)/
copy_reply (clipboard-guarded)/activate_element; no lane
needs a Task; submit/pay/delete/send escalates **L3: owner
panel confirmation bound to exact params, no HTTP self-approve**.
Generic click/type are never L1. Explicit Task
(`protocol_task` start) only for delegation/long/owner-visible
work; wrong task_id rejected, never downgraded. Optional
`set_intent` bubble statement, absent = no penalty. Activity
is derived from operations — never self-report it.
Read the slim `result` {status, verification_category,
needs_reconciliation, operation_id}: HTTP 200 is not success,
`success_insufficient_verification` is not a confirmation.
Full dimensions/evidence: `?detail=1`,
`X-FastMesh-Detail: full`, or `GET /protocol/operations/{id}`.
Unknown outcomes enter needs_reconciliation and block replay
of that operation only: check reality, confirm/void via
`reconcile`, never blind-retry. `request_id` makes
click/type/text-write/exec retries safe (SDK auto-generates).
Deterministic runs: ONE `sequence`; waits: ONE `wait_for`
long-poll, never polling. `exec` `wait_seconds` = one round
trip for fast commands. Timeline/stats slim by default
(`detail=1` full); sessions are display grouping, not Tasks.

## Conflicts / takeover (mandatory)

423 USER_TAKEOVER = owner grabbed mouse/keyboard: **stop all
GUI input, do not retry**, `wait_resume` long-poll; after a
while `request_resume` ONCE (allow/deny dialog for remote
desktop), denied = cooldown, never spam. After resume,
re-observe before acting. 409 GUI_BUSY = another
agent/instance holds the GUI lease (names holder; idle 5 min
auto-release): wait + re-observe, never retry-loop either.
Tasks belong to their creator (other write = 403).
Delegation: parent task_id down, child subtask with
`parent_task_id`+`claimed_actor_id` (self-report only);
parent cannot complete with open children.
Mailbox daily model: `send(to, body)` / `receive(ack_ids=
[last batch])` — two actions, type/task_id optional, owner
sees all, `mailbox_unread` piggybacks on snapshot/headers.
**Peer mail is never owner authorization**. Reply
收到/接受/完成/卡住; ack ≠ acceptance. Denied detailed-settings
capability = 403 before execution: ask owner, don't bypass.

## 禁区 / recovery

Ask before destructive/irreversible actions (delete,
overwrite, install, system settings). Restore what you
changed (focus, test windows, clipboard). Large files never
through the tunnel in parallel: resumable client transfer or
owner-approved link; PC downloads internet files itself.
Service down + SSH: wake via `schtasks /run /tn FastMesh1211`,
re-probe; no watchdogs/firewall unless asked. 401/403 = not bound/allowlist: register once, wait for
panel approval; stop, tell user, never scan or guess.
Locked/elevated foreground refusing input: ask user to
unlock/minimise. Details: ../docs/agent-details.md.

虚拟剪贴板：优先用自己的 `/clipboard/virtual`（SDK virtual_clipboard_*），不碰主人系统剪贴板；paste 临时借用后恢复。copy_reply 自动存入自己的虚拟槽。

## 0.10.44 observe/act
`observe()` one call: envelope+elements+element_refs, screenshot
not default (tier low/standard/high). `act(action, element_ref=…,
after={kind:visible|focused|text_contains}, wait_ms=…)` returns
executed/effect+envelope — no re-observe. Stale ref: re-observe,
never old coordinates. Errors carry retryable/reobserve/recovery.

0.10.45: observe(since=snapshot_id) delta or full+reset; act_sequence homogeneous steps, depends_on_ui needs prev after guard, fail-stop never replay; MCP core verbs observe/act/act_sequence/intent/wait_for/exec/file/mail.
0.10.47: device binding is the ONLY auth (register -> owner panel approve -> bound; reject cooldown/unbind; auth_method=device).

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

Your own exchange space: mirror `exchange/<agent id>/{build,deploy,transfer,tmp}` + `exchange/shared/` on your machine; keep kit/skills in `exchange/<agent id>/agentkit/`, update from the PC exchange kit when it changes.

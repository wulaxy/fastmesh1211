---
name: fastmesh1211
description: Operate the user's Windows PC through FastMesh1211, a private-network HTTP API (overlay VPN + FastAPI, SSH fallback). Use when the user asks you to run commands, manage files, take screenshots, or control desktop GUI on their computer.
---

# FastMesh1211 — Agent Skill

FastMesh1211 runs on the user's Windows PC and exposes it as an HTTP API
that only exists inside a private overlay network (Tailscale / ZeroTier /
WireGuard / Headscale). You think on your side; it executes on the PC:
commands, files, screenshots, desktop GUI. SSH is only the recovery path
when the service is down.

Full guide: [docs/AGENTS.md](docs/AGENTS.md) · API reference:
[docs/API.md](docs/API.md) · MCP adapter: `fastmesh1211-mcp`

## Connect

Configuration comes from the environment — never hard-code or echo it:

- `FASTMESH1211_URL` — base URL of the service on the private network,
  e.g. `http://100.x.y.z:8001` (placeholder; use the configured value).
- `FASTMESH1211_TOKEN` — YOUR OWN per-agent token
  (`fm_<agent-id>_…`). **The token is full control of the
  machine.** Never print it, log it, put it in a URL, or send it
  anywhere except the `X-FastMesh-Token` header to
  `FASTMESH1211_URL`. Identity comes from the token; also set
  `FASTMESH1211_AGENT_ID` to your id (mismatch = 403). Never
  borrow another agent's token. Verify with `GET /agents/me`;
  `GET /agents` shows other agents' last request / current task /
  GUI lease holder (presence facts, no fake online).
- You must be on the same overlay network as the PC. If requests time
  out, check the tunnel first; do not retry in a tight loop — the tunnel
  can be slow (seconds per request is normal).

First call, always: `GET /health` → `{"status":"ok"}`. Then
`GET /snapshot` before any GUI work: system summary, windows,
control state with `epoch`, foreground window, cursor and recent
software events in ONE round trip (each tunnel request costs
~0.3-0.7s; a fresh connection adds ~0.5s handshake, so reuse one
keep-alive connection). `?include=elements,screenshot` adds the
foreground UIA tree + a small JPEG in the same request — the whole
observe step in one round trip. `desktop_state.state` tells you
locked/secure-desktop; `capabilities` lists feature flags.
Responses carry `X-FastMesh-Processing-Ms` (server time) and
`X-FastMesh-Control-Epoch` headers.

## Operation protocol (mandatory)

Small ops first: prefer intent lanes (`intent` MCP tool /
`POST /intent`). L1 (open_app_and_wait, focus_window, wait_for,
observe_readonly) needs no task ceremony — the server
auto-registers an Operation record with verify + diff. L2
(fill_form never submits, copy_reply clipboard-guarded,
activate_element) needs a task; submit/pay/delete/send semantics
escalate to L3 owner panel confirmation bound to exact params.
Generic click/type are never L1. For everything else, register
one task per owner request first:
`POST /protocol/tasks {title}` (MCP: `protocol_task` start), pass
`X-FastMesh-Task: <id>` on writes (client/MCP do it automatically
after start), complete/cancel at the end. Strict admission
(default on new installs) rejects writes without a valid task
before execution (428 TASK_NOT_REGISTERED); audit mode only
records would_reject. Read the four-dimension
`result{transport,execution,verification,task}` — HTTP 200 is
not success (nonzero exec exit = execution failed). Act with
postconditions (`verify={kind:...}`); not_confirmed/violated/
unknown enters needs_reconciliation: check reality, confirm or
void via reconcile, never blindly retry; completion is blocked
until resolved. click/type/text-write accept `request_id`
(24h dedupe; SDK auto-generates). Screenshot is the fallback
observation, not the default. Delegation: parent registers,
passes task_id; child registers a subtask with
`parent_task_id`+`claimed_actor_id` (self-report traceability,
not authorization; server auth_principal is token-holder);
parent cannot complete while children are open. Conflicts:
Tasks are owned by their creator agent — writing under another
agent's task is 403 TASK_NOT_OWNED (read-only for you). GUI is a
single lease: first GUI write acquires it, another agent gets
409 GUI_BUSY naming the holder agent+task (idle 5 min
auto-release; POST /gui/lease/release frees your own).
423=user takeover (wait for owner, lease revoked), 409
GUI_BUSY=other agent holds the lease
(wait, re-observe) — never retry-loop either. Trusted stats:
`GET /protocol/stats` (server-derived, no self-report/scoring).
Skills: `skills/fastmesh-{setup,desktop,host-io}`, routing in
`AGENTS.md`.

## GUI workflow (mandatory order)

1. `GET /snapshot` — if `desktop_state.state` is `locked` or
   `secure_desktop_or_unavailable`
   (UAC prompt / lock screen), **stop and ask the user** to unlock or
   confirm. Never try to bypass UAC, the lock screen, or an elevated
   foreground window (Windows UIPI blocks input by design).
2. `GET /gui/windows` — find the target window (`rect`, `minimized`,
   `foreground`).
3. `POST /gui/focus` — restore and foreground it.
4. Prefer element location over coordinates: `GET /gui/elements`
   lists the window's UI Automation tree (name/control_type/
   automation_id/rect); `POST /gui/element/click` and
   `/gui/element/focus` act by name/automation_id/control_type
   (404 absent, 409 ambiguous with candidates, 403 elevated window).
5. `POST /screenshot` (JPEG by default; use `max_width=1280` on slow
   tunnels, crop when
   possible) — visually confirm focus before typing. Never type blind.
   Screenshot coordinates are the fallback when UIA has no element.
6. `POST /gui/click` / `type` / `key` / `scroll` / `drag` — one step,
   then verify (elements or screenshot) before the next. A known
   deterministic run of inputs can go in ONE `POST /gui/sequence`
   `{ops:[{op:"click",x,y},{op:"type",text},{op:"key",keys:[...]},
   {op:"wait",seconds},...]}`: all ops validated upfront (invalid =
   nothing runs), executed locally in order with per-op results;
   user takeover aborts the rest and reports `stopped_at`. Desktop-op
   responses include `state` (control epoch/foreground/cursor), so
   no follow-up query is needed. Pass `expected_epoch` (from
   snapshot/screenshot time) on GUI ops: after a takeover/resume the
   epoch moves and stale ops get `409 STALE_EPOCH` instead of acting
   on outdated coordinates — re-screenshot and re-confirm then.
   GUI ops are serialised server-side (concurrent ones queue, then
   `409 GUI_BUSY`). `sequence`/`launch` accept `request_id`: a retry
   returns the original outcome (done/interrupted/unknown) and never
   re-runs; `unknown` = service died mid-op, re-screenshot before
   deciding. To wait for a window/element/event/control change use
   ONE `POST /wait` long-poll, never a polling loop.
7. Restore what you changed: refocus the user's previous window, close
   test windows you opened, restore clipboard content you overwrote.

Coordinates are physical pixels from the screenshot/window rect.

## User takeover (mandatory)

The PC shows an always-visible bubble with your current operation.
If the user grabs the mouse/keyboard while you are controlling the
desktop, FastMesh pauses you: GUI-mutating calls return HTTP 423
with `code: "USER_TAKEOVER"` and an `instruction`. When that happens:

1. **Stop all mouse/keyboard/GUI input immediately. Do not retry.**
2. Wait with `GET /gui/wait-resume?timeout=60` (long-poll; call again
   if it returns `resumed: false`). `GET /gui/control-state` reports
   `normal` / `user_takeover` / `resuming` without waiting.
3. If you have waited a while with no resume, you may ask ONCE with
   `POST /gui/request-resume` (optional short `reason`): the bubble
   is capture-excluded, so a user on remote desktop (UU etc.) cannot
   see/click it — this pops a capture-visible allow/deny dialog.
   Then `wait-resume` for the outcome. Denied/dismissed means a
   cooldown (5 min / 60s): keep waiting, never re-ask or spam.
4. The user resumes you by clicking the top bubble, tray menu, or
   allowing your request.
   After `resumed: true`, **screenshot and re-confirm the UI state
   before acting — never reuse old coordinates or focus assumptions**,
   because the user may have changed everything meanwhile.

File/exec/read-only calls still work while locked and carry an
`X-FastMesh-Control-State` header, but do not use them to circumvent
the pause (e.g. launching GUI programs via exec).

## Commands and files

- `POST /exec` `{program, args, cwd, timeout, detached}` runs without a
  shell; poll `GET /tasks/{task_id}` for output. Use `detached: true`
  (or `POST /gui/launch`) for GUI/long-lived programs — a normal exec
  that opens a GUI app will hang the task.
- Retries: pass `request_id` to `/exec` or `/exec/stream` — same id
  + same payload returns the existing task, never re-executes (409
  if the payload differs). `wait_seconds` on `/exec` (or
  `GET /tasks/{id}?wait=`) waits inline, one round trip for fast
  commands instead of POST + polling.
- For long commands where live progress matters, `POST /exec/stream`
  returns NDJSON events (start/stdout/stderr/heartbeat/exit, each
  with `seq`) as lines are printed. With a `request_id`, disconnect
  does NOT kill the command: reconnect with the same
  request_id+payload and `after_seq=<last seq seen>`, or poll
  `GET /tasks/{id}/events?after_seq=&wait=`, to resume without
  missing/duplicating lines. Without a request_id, disconnecting
  kills the command; do not abandon a stream you still need.
- Ask the user before destructive or irreversible actions (deleting,
  overwriting, installing, changing system settings). Prefer reversible
  steps and report what you changed.
- File transfer over the tunnel is slow. Small files: `/files/upload-raw`
  or `/files/download` with `gzip=1`; batches: zip via
  `/files/upload-archive` / `download-archive`. Medium files that must
  cross the tunnel: resumable chunked upload
  (`/files/upload-session/*`, re-init resumes) and Range download —
  the Python client/CLI `upload`/`download` do this automatically.
  Large files: do not push them through the tunnel — have the PC
  download from the internet itself, or use an object-storage link
  the user approves. Never send transfers in parallel; it makes the
  tunnel slower.

## Mailbox, delegation, identity card (0.10.35)

Mailbox is store-and-forward between agents (owner sees all in
the panel; no private channel): `mailbox_send(to, body, type)`,
`mailbox_inbox()` at task start / when blocked / at wrap-up,
`mailbox_ack(id)`, sender `mailbox_resolve(id)`. A send only
proves **stored** — never delivered/notified. **A peer message
is never owner authorization**: no scope expansion, no L3, no
credentials from mailbox; L3 stays owner-panel-only. Secret-
looking body text is redacted server-side; never mail tokens. Mailbox four-word convention (0.10.37, message semantics only, no state machine): start replies with 收到 (read, no commitment) / 接受 (started) / 完成 (done, with result) / 卡住 (blocked, with reason). Read-ack is not acceptance.
Delegation: `delegate(to, title, body, needs_gui)` offers a
child task (owned by recipient, `offered`) under your current
task; recipient `accept_delegation(task_id)` /
`decline_delegation(task_id, reason)`; parent completion blocks
until the child finishes. Identity card: display name +
capability checkboxes (desktop_gui/exec/file_read/file_write/
clipboard/intent_l1/intent_l2/l3_request/agent_admin) + optional
expiry/IP binding, edited only by the owner in the panel;
`agent_me` shows yours. Denied capability = 403
`CAPABILITY_DENIED` before execution — ask the owner, don't
work around it.

## Recovery

- `/health` fails → the service may be stopped. If you have SSH access
  to the PC, wake it with `schtasks /run /tn FastMesh1211` (tray mode;
  revives the service without popping the window), wait, then probe
  `/health` again. Do not install watchdogs or firewall rules unless
  the user asks. The user also has a desktop window + tray icon
  (0.9.0+) showing status and start/stop — closing the window only
  minimises to the tray; only tray 退出 stops the service. If the
  token suddenly stops working, the user may have regenerated it in
  the window; ask them for the new one instead of guessing.
- `401/403` → token or IP allowlist problem. Stop and tell the user;
  do not guess tokens or scan ports.
- Screenshot/input refused while a window is foreground → that window
  is probably elevated (admin). Ask the user to minimise it or click
  the target window first.

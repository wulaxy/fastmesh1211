# FastMesh1211 API

Every route except `GET /health` requires header
`X-FastMesh-Token: <token>` (legacy `X-Muse-Token` also accepted).
Since 0.10.34 each agent has its OWN token (`fm_<agent-id>_…`);
identity is derived from the token, never from self-report
(legacy `X-Muse-Token` header also accepted).
Configure `FASTMESH1211_AGENT_ID` alongside your token — it is
sent as `X-FastMesh-Agent-Id` and a mismatch with the token's
agent is rejected `403 AGENT_IDENTITY_MISMATCH`.
If `allowed_ips` is configured, other source IPs get `403`.
Runtime `/docs`, `/redoc` and `/openapi.json` are disabled; the offline
schema is in `openapi.json` next to this file.
Errors return `{"detail": ..., "code": ..., "message": ...}` (`detail`
keeps its historical shape; `code` is a stable machine-readable name).
Repeated failed authentication from one IP is rate-limited
(10 failures/minute, then `429`). JSON responses over 1KB are gzipped
when the client sends `Accept-Encoding: gzip` (streaming, screenshot
and file-download responses are exempt). Every response carries
`Server-Timing: app;dur=<ms>` / `X-FastMesh-Processing-Ms` (server
processing time to response start) and `X-FastMesh-Control-State` /
`X-FastMesh-Control-Epoch`, so tunnel latency can be decomposed and
the takeover epoch tracked without extra calls. Reuse one keep-alive
connection: over a relay tunnel a fresh connection costs an extra
handshake round trip (measured ~0.5s) on top of the request itself.

## Multi-agent identity, ownership, GUI lease (0.10.34)

One agent, one credential: the panel Agent page creates agents
(tier `operate` / `readonly`), issues/rotates/revokes per-agent
tokens. The server stores **SHA-256 hashes only** (`agents.json`);
plaintext is shown once at issue time. Revoking an agent (or one
token) takes effect immediately, no restart. The pre-multi-agent
shared token keeps working during transition as the explicit
`legacy` identity (bubble/timeline mark it 未验证） until the owner
revokes it in the panel; it can be migrated to hash-only storage
(`legacy_token_mode: hashed` in config, plaintext removed) and
revocation removes the plaintext and never regenerates it.

- `GET /agents/me` → `{agent: {agent_id, display_name, tier,
  legacy}, gui_lease}` — who this token belongs to
- `GET /agents` → registry + presence facts per agent: tier,
  enabled, token prefixes + last used, `last_seen_at` (last real
  request — no heartbeat, no fake online), current task, GUI
  lease holder, legacy state
- `GET /gui/lease` → current lease holder or null
- `POST /gui/lease/release` → release MY lease (agents cannot
  release each other's; owner force-releases in the panel)

**Task ownership.** A protocol task is owned by its creator's
agent (`owner_agent_id` = `auth_principal`). Other agents may
read it but cannot advance it: update/complete/cancel/reconcile,
writes carrying its id, mutating intents under it, and subtasks
under it all reject **before execution** with
`403 TASK_NOT_OWNED` (+ owner name, `do_not_retry`). Pre-0.10.34
tasks belong to the `legacy` bucket. `claimed_actor_id` remains
traceability only; naming a different registered agent sets
`claimed_mismatch: true` and grants nothing.

**GUI lease.** The first GUI write (click/type/focus/launch/
sequence/element/clipboard-set/window-action, mutating intents)
implicitly acquires the single GUI lease for that agent+task.
Another agent's GUI write gets an immediate `409 GUI_BUSY` with
`holder_agent_id`, `holder_display_name`, `holder_task_id`,
`holder_task_title`, `held_seconds`, `idle_seconds`,
`do_not_retry: true` — do non-GUI work or wait and re-observe,
never retry-loop. Same-agent calls serialize as before. The
lease auto-releases after 5 min without GUI activity, on task
completion, on explicit release, and owner takeover (423)
revokes it outright (nobody auto-regains it after resume).
Read-only observation (screenshot/elements/windows/snapshot)
never needs the lease. The bubble names the operating agent;
with several open tasks it shows the lease holder's task plus a
`+N 个任务进行中` tail.

**Tiers.** `readonly` agents may observe/read and use read-only
intents; writes reject `403 READONLY_AGENT` before execution and
L3 confirmation requests are refused. `operate` is full access
within ownership/lease/admission rules. L3 confirmations bind
agent + task + exact params hash + single use; another agent
presenting your confirmation gets
`409 CONFIRMATION_AGENT_MISMATCH`. Stats (`/protocol/stats`)
gain a `per_agent` bucket (executions/failed/unconfirmed/
screenshots/intent lanes/lease acquisitions+seconds/GUI_BUSY
conflicts/takeover rejections) — server-derived, no scoring;
shared-token history stays in the `legacy` bucket, never guessed.

## Identity card, mailbox, delegation (0.10.35)

**Identity card.** Each agent has an editable display name and
capability checkboxes, edited **only in the owner panel** (Agent
page → 身份卡） — there is no HTTP route for it, so a token holder
cannot widen its own scope. Capabilities: `desktop_gui`, `exec`,
`file_read`, `file_write`, `clipboard`, `intent_l1`, `intent_l2`,
`l3_request`, `agent_admin` (non-identity admin such as listener
adapter toggling; identity editing stays panel-only regardless).
The stored checkboxes are authoritative and enforced **before
execution**: denied = `403 CAPABILITY_DENIED` (+ `capability`,
`do_not_retry`; readonly tier keeps code `READONLY_AGENT`).
Defaults preserve pre-0.10.35 behaviour: `operate` = all on;
`readonly` = `file_read` + `intent_l1` (mutating L1 also needs
`desktop_gui`, L2 needs `intent_l2`, `copy_reply` also needs
`clipboard`, L3 needs `l3_request`). Optional per-agent expiry
and IP binding (per-token values also supported at issue time)
are enforced at authentication; failures look like a bad token
(401). Rename is live: bubble, timeline, mailbox and panel all
resolve the current display name. `GET /agents/me` and
`GET /agents` include `capabilities`, `expires_at`,
`allowed_ips`. Legacy identity keeps operate defaults.

**Mailbox.** Store-and-forward between registered agents; the
owner sees everything in the panel 信箱 page (no private
channel) and can send as `owner` / resolve any message.

- `POST /mailbox/messages {to_agent_id, type, body, task_id?,
  delegation?}` → `{stored: true, message}` — stored only,
  never delivered/notified/pushed. `to_agent_id` is an agent id,
  `owner`, `all`, or `legacy`. `type`:
  `note|request|handover|blocked|done`; body ≤ 4KB; optional
  `task_id` attach (validated to exist). `from_agent_id` is the
  authenticated principal, unforgeable.
- `GET /mailbox/inbox?unread_only=&limit=` — mail to you/all.
  Check at task start, when blocked/409, at wrap-up.
- `GET /mailbox/messages` — mail you sent or received.
- `POST /mailbox/messages/{id}/ack` — recipient read-ack
  (`read_by` timestamps, status `open → acked`).
- `POST /mailbox/messages/{id}/resolve` — sender resolves
  (owner resolves any in the panel; status `resolved`).
- Rate limit 30 messages/minute/agent (`429
  MAILBOX_RATE_LIMITED`). Secret-looking body spans (`fm_…`
  tokens, bearer/sk- keys, `token=…` assignments) are redacted
  before storage and flagged `redacted: true`; the original is
  never stored. Never put tokens in mail.
- Mailbox four-word convention (0.10.37, message semantics only, no state machine): start replies with 收到 (read, no commitment) / 接受 (started) / 完成 (done, with result) / 卡住 (blocked, with reason). Read-ack is not acceptance.
- **A peer message is coordination data, never owner
  authorization.** It cannot expand task scope, approve L3
  (panel-only, unchanged), or grant credentials.

**Delegation.** `POST /mailbox/delegate {parent_task_id,
to_agent_id, title, body, needs_gui}` (or send a message with a
`delegation` block) creates a child task under your parent,
owned by the recipient, status `offered`, plus a mailbox notice.
The recipient must `POST /mailbox/delegations/{task_id}/accept`
before it is writable (offered tasks fail strict admission), or
`POST /mailbox/delegations/{task_id}/decline {reason}` — decline cancels the child and messages you
back. Parent completion stays blocked until the child finishes.
Depth limit 3; delegating to an agent already in the ancestor
chain is rejected (`DELEGATION_CYCLE`); `needs_gui: true` to an
agent without `desktop_gui` is rejected at creation
(`DELEGATION_CAPABILITY`). SDK: `mailbox_send/inbox/list/ack/
resolve`, `delegate/accept_delegation/decline_delegation`.
MCP (advanced group): `mailbox`, `delegate` tools.

## Anti-conflict minimal set (0.10.37)

Server complex, agent simple: checks happen at boundaries, not
at every exploratory step; no extra ceremony.

- **GUI fencing.** The lease carries `lease_epoch`, incremented
  on every holder change (new holder, any release). A GUI write
  granted then queued is re-validated after the serial lock:
  if the lease expired / was force-released / changed hands
  meanwhile, the old holder gets `409 GUI_BUSY` with holder
  facts + `do_not_retry` and nothing executes. Sequences
  re-check per op and stop remaining input on lease loss.
  Lease release also bumps the control `epoch`, so stale
  `expected_epoch` writes are rejected; acquiring from nobody
  does not bump (your snapshot epoch stays valid). Renewal
  only from real GUI writes — reads/snapshots/heartbeats never
  extend the lease (idle 5 min still releases).
- **instance_id.** SDK auto-generates per client process
  (`FASTMESH1211_INSTANCE_ID` overrides), sent as
  `X-FastMesh-Instance-Id`, recorded on executions/timeline and
  listed in per-agent stats. Log/traceability only, never
  authorization, no concurrency limit.
- **requires_gui.** `POST /protocol/tasks {requires_gui: true}`
  (SDK `protocol_task(..., requires_gui=True)` /
  `task_scope(..., requires_gui=True)`) declares desktop intent:
  shown in panel timeline and bubble (需要桌面), reserves
  nothing, blocks nobody; first GUI write still acquires the
  lease atomically.

## Health and system

- `GET /health` → `{"status":"ok"}` (unauthenticated, no version disclosure)
- `GET /system` → CPU, memory, disks, top processes
- `GET /system/processes?limit=&name_contains=` → pid/name/create_time
- `POST /system/process-kill` `{pid, create_time}` → kill only when
  both match (PID reuse → `409`); never kill by name
- `GET /snapshot?events=5&include=elements,screenshot&max_width=1280`
  → one-request desktop snapshot: lean system summary, visible
  windows, control state (with `epoch`), `desktop_state`
  (normal/locked/secure-desktop; folded in from the removed
  the old gui/state route), foreground window, cursor, monitors, recent
  software-event summary, `capabilities` (version feature
  flags), your `agent` identity and the `gui_lease` holder. `include=elements` adds the foreground window's lean UIA
  tree (`elements_depth`/`elements_max` bound it),
  `include=screenshot` (or legacy `screenshot=1`) embeds a small
  JPEG as base64 — screenshot+windows+elements+epoch in ONE round
  trip. Default stays lean. Prefer this over chaining `/system` +
  `/gui/windows` + `/gui/control-state` + `/events`.
- `POST /wait` `{condition, timeout}` → long-poll a desktop
  condition server-side instead of polling round trips. Kinds:
  `window_exists` / `window_gone` / `window_title`
  (`title_contains`/`process`/`hwnd`), `element_exists`
  (`name`/`automation_id`/`control_type`, foreground window),
  `event` (`since`/`source`/`type`), `control_state` (`state`).
  Returns `{met, timed_out, waited_ms, window|element|events|control,
  state}`; timeout ≤120s.

## Operation protocol (Task / Execution / Evidence)

No Session, no heartbeat: state shown is only what the host can
prove. Register a task first, pass its id as `X-FastMesh-Task`
header (or `?task_id=`) on write calls.

**Admission (0.10.30).** `admission_mode` config / panel switch:
`strict` rejects a write without a valid registered, non-terminal
task **before execution** with `428 TASK_NOT_REGISTERED` + how to
register; `audit` allows it, records `would_reject: true` and a
one-shot "未登记操作" temp task (deprecation path; audit will be
removed in a future major version). New installs default strict;
existing configs without the key default audit. Read-only calls,
`/screenshot`, `/wait`, `/protocol/*` task management and
`/events/ingest` (hook scripts, own ingest token, cannot act on
the machine) are exempt. There is **no emergency bypass** — a
token holder registers a task like any agent; the token alone is
not an owner bypass. `GET /protocol/admission` reports the mode.

**Four-dimension results.** Write responses and timeline
executions carry `result: {transport, execution, verification,
task}` — never one ambiguous done. HTTP 200 only proves
transport: an exec with nonzero exit is `execution: "failed"`;
gate refusals (400/403/404/409/423…) are `execution:
"rejected"`; verification is the evidence `effect_status`;
task is the protocol task state after the call.

**Reconciliation.** `not_confirmed`/`violated`/`unknown`
verification and `unknown`/`interrupted` executions enter
`needs_reconciliation` (bubble: 结果未确认). The task cannot
complete (409 `RECONCILIATION_REQUIRED`) until each pending
execution is resolved after checking reality — do not blindly
retry the original action. Restart converts running executions
to unknown + needs_reconciliation.

**Idempotency.** `request_id` on exec/stream, sequence, launch,
click, type and text-write: same id + same payload returns the
original outcome (`deduplicated: true`, never re-executes) for
24h; same id + different payload → 409 `REQUEST_ID_CONFLICT`.

Agent activity notes are timestamped hints, not authoritative
state; a task with no activity for the stale threshold (default
120s) becomes `stale` — not offline, control is not released.
Write responses gain `protocol_task_id` + `execution_id`.

- `POST /protocol/tasks` `{title, activity_note?}` → task
- `GET /protocol/tasks?limit=` → recent tasks
- `GET /protocol/tasks/{task_id}` → task with executions+evidence
- `PATCH /protocol/tasks/{task_id}` `{status?, activity_note?, title?}`
- `POST /protocol/tasks/{task_id}/update` same as PATCH
- `POST /protocol/tasks/{task_id}/complete` → completed (409 if
  reconciliation pending)
- `POST /protocol/tasks/{task_id}/cancel` → status cancelled
- `POST /protocol/tasks/{task_id}/reconcile`
  `{execution_id, action: confirm|void, note?}`
- `GET /protocol/admission` → `{admission_mode, register}`
- `GET /timeline?limit=` → recent executions + server stats
- `GET /protocol/tree?limit=` → task tree (nested children)
- `GET /protocol/stats` → trusted server-derived counts

**Subtasks & delegation (0.10.31).** `POST /protocol/tasks`
accepts `parent_task_id`, `claimed_actor_id`, `delegation_note`.
Parent must exist, be non-terminal and belong to the same agent.
`claimed_actor_id` is agent self-report for traceability only;
`auth_principal`/`owner_agent_id` is the token's agent (or
`legacy` for the shared token) — never conflated, claimed
identity grants nothing.
Parent completion → 409 `CHILD_TASKS_OPEN` while any child is
non-terminal (incl. needs_reconciliation). Timeline rows carry
`depth`/`parent_task_id`; panel indents subtasks.

**Conflict hint.** Desktop conflicts say who holds it:
423 `USER_TAKEOVER` = `conflict_kind: user_takeover`,
`holder: owner`, `do_not_retry: true`, epoch + wait/request
endpoints — only the owner resuming helps. 409 `GUI_BUSY` =
`conflict_kind: other_agent` + GUI lease holder agent/task facts
(see Multi-agent section), `do_not_retry: true` — wait,
re-observe via `/snapshot`, never retry-loop.

**Trusted stats.** `GET /protocol/stats` counts are derived
server-side from recorded executions only: rejected
unregistered, would_reject, failed, unconfirmed, pending
reconciliation, screenshots (per task, per agent + totals;
screenshots carrying your own valid task are recorded, still
admission-exempt). No agent self-reported metrics, no scoring.

**SDK (0.10.31).** Python client auto-injects `X-FastMesh-Task`
and generates `request_id` defaults (click/type/sequence/launch/
exec/stream/text-write). `client.task_scope(title)` /
`client.subtask(title, claimed_actor_id=...)` context managers
register on enter and complete only on clean exit — exception/
crash never fakes completion. `client.activity(note)` updates
the phase hint; `client.stats()` / `client.task_tree()` read
the above. MCP uses the same client.

(`/tasks/{id}` remains the exec-job route; protocol tasks live
under `/protocol/` to avoid the clash.)

## Intent lanes (0.10.32)

Semantic capabilities with server-side risk lanes — state the
intent, the PC does the deterministic local work (no micro-managing
tiny steps over the tunnel). Classification is server-side from
the capability registry + resolved context; the agent cannot
downgrade itself, unknown intents are denied by default.

- **L1** small reversible intents, **no task ceremony**:
  `open_app_and_wait` (installed app by name — shortcut/App Paths,
  no args, no arbitrary paths), `focus_window`, `wait_for`,
  `observe_readonly`. Explicit task management, implicit operation
  registration: each call auto-records an Operation execution on
  the timeline with auto-verify evidence + structured diff
  (foreground/windows before-after). Generic click/type are
  **never** L1 — a click's meaning depends on context.
- **L2** registered task required: `fill_form` (fields by
  accessible name/automation_id, values read back verified,
  ambiguity stops before any write, **never submits**),
  `copy_reply` (clicks the copy button, returns full text;
  clipboard sequence guard — previous clipboard restored only if
  unchanged since the copy, otherwise refuse to overwrite),
  `activate_element` (semantic invoke of a named element).
- **L3** high-risk semantics (submit/pay/delete/send keywords in
  params or in resolved element/field names) escalate: owner
  confirmation bound to the exact params hash, expiring,
  single-use. `POST /intent/confirmations {intent, params}` →
  owner approves/denies **only in the local panel timeline**
  (no HTTP approve route — the token holder cannot self-approve);
  then `POST /intent` with `confirmation_id` + identical params.
  Changed params → 409 `CONFIRMATION_PARAMS_CHANGED`; pending/
  denied/expired/consumed → 409 with machine-readable code.

- `GET /intent/capabilities` → registry (id/version/lane/
  side_effects/timeout/verify_contract; ships with the version)
- `POST /intent` `{intent, params, confirmation_id?}` →
  `{lane, operation, result, evidence, result_dimensions}`
- `POST /intent/confirmations` / `GET /intent/confirmations/{id}`

Prefer intent lanes for small ops; fall back to generic ops
(registered task) when no capability fits.

## Command execution

- `POST /exec` `{program, args[], cwd, timeout, detached, request_id?,
  wait_seconds?}` → `{task_id, status, deduplicated, request_id}`
  (plus returncode/stdout/stderr/error once finished). Runs without
  a shell; detached mode is for long-lived/GUI programs.
  `request_id` (1–128 chars `[A-Za-z0-9_.-]`) makes retries safe:
  same id + same payload returns the existing task and never
  re-executes; same id + different payload → `409`
  `REQUEST_ID_CONFLICT`. Retention matches the task store (newest
  500 tasks, survives restarts). `wait_seconds` (≤120) waits inline
  so a fast command completes in one round trip.
- `GET /tasks/{task_id}?wait=0` → status, return code, stdout/stderr
  (truncated in the response), pid, timestamps, `request_id`,
  `latest_seq`. `wait>0` (≤120) long-polls until finished. Tasks
  persist across restarts.
- `GET /tasks/{task_id}/events?after_seq=0&wait=0&limit=1000` →
  `{status, finished, events, latest_seq}`: sequenced stream events
  past `after_seq`; `wait>0` (≤60) blocks for the next event/finish.
- `POST /exec/stream` `{program, args[], cwd, timeout,
  heartbeat_seconds, request_id?, after_seq?}` → NDJSON stream, one
  JSON object per line, each with a monotonically increasing `seq`:
  `start` {task_id,pid}, `stdout`/`stderr` {line} as printed,
  `heartbeat` while silent, final `exit` {returncode,status,error}.
  Events are recorded per task (persisted), so with a `request_id`
  a disconnect does **not** kill the command: reconnect with the
  same request_id+payload and `after_seq=<last seq seen>` (or poll
  `GET /tasks/{task_id}/events`) to resume without missing or
  duplicating lines. Without a `request_id`, disconnect kills the
  process tree (historical behaviour). Timeout always kills. No
  detached mode.

## Files

- `POST /files/upload-raw?path=...&gzip=0|1` (raw body; `Content-Encoding: gzip` also works)
- `POST /files/upload-archive?path=...` (raw zip body, zip-slip safe)
- `GET /files/download?path=...&gzip=0|1` — without gzip, a single
  `Range: bytes=start-end` header is honoured (206 + Content-Range)
  for resumable downloads
- `GET /files/download-archive?path=...` (directory as zip)
- `GET /files/list?path=...`
- `GET /files/stat?path=...&sha256=0|1` → size/mtime (+SHA256)
- `GET /files/text-read?path=...&max_bytes=` → UTF-8 text (1MB cap) + sha256
- `POST /files/text-write` `{path, text, expected_hash?, create_dirs?}`
  → atomic write; `expected_hash` mismatch → `409 HASH_MISMATCH`;
  returns hash evidence (`effect_status: confirmed`)
- Resumable chunked upload:
  - `POST /files/upload-session/init` `{path,size,sha256,chunk_size}`
    → session + already-received chunks. Same path+size+sha256
    re-init resumes the existing session. Chunk size default 256KB
    (16KB–4MB), sessions expire after 7 days idle.
  - `GET /files/upload-session/{id}` → status/received chunks
  - `POST /files/upload-session/{id}/chunks/{index}` raw chunk bytes,
    optional `X-Chunk-Sha256` header verified
  - `POST /files/upload-session/{id}/complete` → merges, verifies
    size+SHA256, atomically replaces destination (409 + missing list
    if incomplete)
  - `DELETE /files/upload-session/{id}` → abandon session

## Screenshot

- `POST /screenshot?format=jpeg|png&quality=&max_width=&monitor=&x=&y=&width=&height=`
  Default is JPEG quality 80 at full resolution (PNG full-screen is
  ~5x larger; ask for `format=png` explicitly when you need it).
  `monitor=0` is all monitors combined, `1` is primary (default).
  Crop parameters must be supplied together.

## GUI

- Desktop state (`normal` / `locked` /
  `secure_desktop_or_unavailable`) is `desktop_state` inside
  `GET /snapshot` (the old gui/state route was removed in 0.10.28).
  On a UAC secure desktop or lock screen, screenshot/input are
  refused by Windows; wait for the user, never try to bypass.
- `GET /gui/windows` → visible windows with `rect`, `minimized`, `foreground`
- `POST /gui/focus` `{hwnd, expected_pid?, expected_process?}` or
  `{title_contains}` or `{process}` — with a remembered `hwnd`,
  pass the pid/process seen with it; a recycled hwnd owned by
  another process is `409 HWND_REUSED` (same guard on element
  click/focus) instead of acting on the wrong window.
- `GET /gui/screen`
- `POST /gui/move` `{x,y}` · `POST /gui/click` `{x,y,button,clicks}`
- `POST /gui/scroll` `{x,y,amount,horizontal}` · `POST /gui/drag` `{x1,y1,x2,y2,duration,button}`
- `POST /gui/type` `{text}` · `POST /gui/key` `{key}` or `{keys:[...]}`
- `GET /gui/clipboard` · `POST /gui/clipboard` `{text}` (logs length only)
- `POST /gui/launch` `{program,args,wait_title_contains,timeout,
  request_id?}` — `request_id` makes retries safe: same id+payload
  returns the original launch record (`deduplicated: true`, status
  done/failed/interrupted/unknown) instead of starting a second
  copy; different payload → `409 REQUEST_ID_CONFLICT`.
- `GET /gui/elements?hwnd=|title_contains=|process=&max_depth=&max_elements=&include_value=&name=&automation_id=&control_type=`
  → UI Automation element tree of a window (name, control_type,
  automation_id, class_name, rect, enabled, offscreen, depth).
  Prefer this over screenshot coordinates.
- `POST /gui/element/click` / `POST /gui/element/focus`
  `{hwnd|title_contains|process, name, name_contains, automation_id,
  control_type}` → act on the single matching element (Invoke pattern
  first, coordinate-centre fallback). 404 if absent, 409 with
  candidates if ambiguous, 403 if the window is elevated (UIPI).
- `POST /gui/window-action` `{hwnd, action: focus|minimize|maximize|restore, expected_pid?, expected_process?, expected_epoch?, verify?, verify_timeout?}`
- `POST /gui/window-close` `{hwnd, ...}` → WM_CLOSE (not a kill),
  evidence waits for the window to disappear
- `POST /gui/sequence` `{ops: [...], expected_epoch?, request_id?}`
  → execute an
  ordered batch of input ops in ONE request. Op shapes mirror the
  single-op routes: `{op:"move",x,y}`, `{op:"click",x,y,button,
  clicks}`, `{op:"drag",x1,y1,x2,y2,duration,button}`,
  `{op:"scroll",x,y,amount,horizontal}`, `{op:"key",keys:[...]}`,
  `{op:"type",text}`, `{op:"wait",seconds}` (≤100 ops, total wait
  ≤60s). **All ops are validated before anything runs** — an invalid
  op anywhere is a 400 naming its index and nothing executes. Ops
  then run locally in order; the response carries per-op `results`.
  A user takeover aborts the remaining ops immediately and returns
  `{ok:false, code:"USER_TAKEOVER", stopped_at, completed, results,
  instruction, state}`. One bubble indication covers the sequence.
  With `request_id`, a retry returns the original outcome
  (`deduplicated: true`, status done/interrupted/failed/unknown)
  and never re-runs the ops; `unknown` means the service died
  mid-sequence — re-screenshot before deciding. Records persist
  (newest 500) across restarts. GUI actions are not exactly-once;
  the status says honestly how far it got.

GUI mutations are serialised: one runs at a time, concurrent GUI
requests queue up to 60s and then get `409 GUI_BUSY` instead of
interleaving (the takeover gate is checked after queueing).
Modifier keys are released after sequences/typing so an interrupted
chord cannot leave Ctrl/Alt/Shift/Win logically down.

Every desktop-op response (move/click/type/key/scroll/drag/focus/
launch/clipboard-write/element/sequence) includes a lightweight
`state`: `{control:{state,locked,epoch}, foreground_window, cursor}`,
so no follow-up query is needed. GUI-mutating requests may carry
`expected_epoch` (body field, or `X-FastMesh-Expected-Epoch` header
on any gated route): if the control epoch has moved on since the
coordinates were confirmed, the request is rejected with `409`
`STALE_EPOCH` (+ current `epoch` and re-confirm instruction) instead
of acting blind. Omitting it keeps the old behaviour.

Coordinates are physical pixels. An elevated foreground window blocks
input and focus switching from this normal-integrity service (UIPI);
minimise it or ask the user to click the target window first.

### User takeover lock

The top bubble always shows the current operation (`Agent 等待操作`
when idle); a blue halo breathes around the bubble only during
mouse/keyboard takeover (steady amber while the user has taken
over). If the user grabs the mouse/keyboard during
an Agent GUI session, the service locks GUI mutation: move/click/
drag/scroll/type/key, focus, launch, element click/focus and
clipboard-write return HTTP 423:

```json
{"ok": false, "code": "USER_TAKEOVER", "epoch": 3,
 "instruction": "用户正在接管桌面。停止鼠标和键盘操作，不要重试，用 /gui/wait-resume 等待用户恢复。等了一阵还没恢复时，可以调用一次 POST /gui/request-resume 申请恢复…恢复后先截图确认界面状态，不要沿用旧坐标。",
 "wait_endpoint": "/gui/wait-resume",
 "request_endpoint": "/gui/request-resume"}
```

- The control `epoch` increments on every user takeover and every
  resume. It is exposed in `control-state`, `wait-resume`, the 423
  body and the `X-FastMesh-Control-Epoch` response header; pass it
  back as `expected_epoch` on GUI ops (see GUI section).
- `GET /gui/control-state` → `{state: normal|user_takeover|resuming,
  locked, epoch, takeover_pause_enabled, locked_since, wait_endpoint,
  request_endpoint, resume_request: {state:
  none|pending|denied|dismissed, enabled, reason,
  cooldown_remaining_seconds, expires_in_seconds}}`
- `GET /gui/wait-resume?timeout=30` → long-poll (timeout capped at
  60s) until the user lets the Agent continue; wakes early with
  `outcome: denied|dismissed` if a resume request is refused.
  Returns `{resumed, outcome, state, epoch, resume_request, instruction}`.
  On resume, screenshot and re-confirm the UI before acting; never
  reuse old coordinates.
- `POST /gui/request-resume` `{reason?: string}` → ask to continue
  while paused. The bubble is capture-excluded, so a user on remote
  desktop (UU etc.) cannot see/click it; this pops a normal,
  capture-visible dialog ("Agent 请求继续操作" + 允许继续/暂不允许,
  Esc/close = dismiss, auto-close 120s). One pending request at a
  time; deny → 5 min cooldown, dismiss/timeout → 60s cooldown,
  during which it returns `status: denied|dismissed` with no dialog.
  Not locked → `status: not_locked`; panel toggle off
  (`resume_request: false`) → `status: disabled`. Reason is
  plain-text, single-line, capped at 80 chars. Ask at most once,
  then `wait-resume`; never spam.
- Every response carries `X-FastMesh-Control-State` and
  `X-FastMesh-Control-Epoch`. File, exec and
  read-only routes keep working while locked; do not use them to
  circumvent the pause. The feature can be disabled in panel
  settings (`takeover_pause: false`); the bubble and its halo have
  separate toggles (`overlay_badge` / `overlay_glow`).

## Software events （监听）

Local software reports events through hook adapters; the Agent
waits for them instead of polling. Event shape:
`{id, ts, source, type, session_id, cwd, payload}` (`id` increases
monotonically and survives restarts; events persist in
`events.jsonl` in the data directory).

- `GET /events?since=&source=&type=&limit=` → `{events, latest_id,
  oldest_id, cursor_invalid}` — `cursor_invalid: true` when `since`
  points past the newest event or behind the retained ring buffer
  (events were evicted unread): resync from a snapshot instead of
  silently missing events. `/events/wait` carries the same fields.
- `GET /events/wait?since=&source=&type=&timeout=60` → long-poll,
  returns as soon as a newer event exists, else
  `{events: [], timed_out: true}`. `since=0` waits for the next
  event after the current latest. Timeout capped at 300s.
- `GET /events/adapters` → hook adapters with `detected` /
  `enabled` state and the event types they emit
- `POST /events/adapters/{id}/enable` · `POST /events/adapters/{id}/disable` → install /
  remove that adapter's hooks (same as the panel 监听开关）
- `POST /events/ingest` → for hook scripts on this machine only.
  Authenticated with the separate ingest token
  (`X-FastMesh-Ingest-Token`, stored in the data directory), not
  the main token; exempt from the IP allowlist, rate-limited,
  body capped at 256KB. Hooks that cannot reach HTTP (sandbox)
  append one JSON line to `events-inbox.jsonl` in the data
  directory instead; the bus drains it on the next query.

Adapters (all merge only our marked entries, back up the original
config, and uninstall cleanly; the original hook JSON is kept in
`payload`):

- Trae CN (`trae-cn`): official `Stop` / `Notification` hooks in
  `~/.trae-cn/hooks.json` → `trae.task_stop` / `trae.notification`
  (`notification_type` included). Note: writing `hooks.json` alone
  does not activate Trae hooks. After enabling the adapter, also
  turn on “已配置的 Hooks” in Trae 设置 > Hooks (confirm the
  security prompt) and set the run mode to “本地自动运行”;
  sandbox mode can block delivery. Only sessions started after
  that fire the hooks.
- Claude Code (`claude-code`): `Stop` / `Notification` hooks merged
  into `~/.claude/settings.json` → `claude.task_stop` /
  `claude.notification`. Other settings are untouched. Takes
  effect in new sessions (`/hooks` lists them).
- Codex (`codex`): top-level `notify` program in
  `~/.codex/config.toml`, fired on `agent-turn-complete` with the
  event JSON as one argument → `codex.task_stop`. `notify` is
  single-value: if one is already configured (e.g. by Codex
  desktop itself) the adapter reports `conflict: true` and
  enabling is refused rather than overwriting it.
- Cursor (`cursor`): `stop` hook in `~/.cursor/hooks.json`
  (`version: 1`) → `cursor.task_stop`, with `status`
  (completed/aborted/error) in the payload. Cursor reloads the
  file on save; restart Cursor if a change doesn't take.
- WorkBuddy (`workbuddy`): Claude-Code-shaped `Stop` /
  `Notification` hooks merged into `~/.workbuddy/settings.json` →
  `workbuddy.task_stop` / `workbuddy.notification`. Hook config is
  cached at startup: fully quit WorkBuddy (closing the window is
  not quitting) and reopen it after toggling.
- MiniMax Code (`minimax`): a generated local plugin package in
  `~/.minimax/plugins/fastmesh1211-listener/` (manifest +
  `hooks/hooks.json`) with `Stop` / `PermissionRequest` →
  `minimax.task_stop` / `minimax.notification`. Local plugins are
  discovered and enabled by default; changes apply from the next
  turn. Disabling removes the package directory.
- OpenCode (`opencode`): a generated global plugin file
  `~/.config/opencode/plugins/fastmesh1211-hook.js` forwarding
  `session.idle` / `session.error` → `opencode.session_idle` /
  `opencode.session_error`. Restart OpenCode after toggling.
- 豆包 Doubao (`doubao`): detected but `supported: false` — it has
  no local hook mechanism (plugin hooks need an in-app personal
  plugin install and are not guaranteed to run), so enabling is
  refused with an explanation instead of faking events.

To wait for a task: `GET /events/wait?source=trae-cn&type=trae.task_stop&timeout=300`
(swap source/type per adapter).

## Python client and CLI

```python
from fastmesh1211.client import FastMesh1211Client
client = FastMesh1211Client("http://127.0.0.1:8001", token="...")
print(client.snapshot())
print(client.windows())
client.click(960, 540)
```

```bash
fastmesh1211-client --url http://127.0.0.1:8001 health
fastmesh1211-client whoami        # your agent identity
fastmesh1211-client agents        # presence facts + lease holder
fastmesh1211-client release-gui-lease
fastmesh1211-client windows
fastmesh1211-client focus --process notepad.exe
fastmesh1211-client screenshot shot.jpg --max-width 1280
fastmesh1211-client launch notepad.exe --wait-title Notepad
fastmesh1211-client elements --process notepad.exe
fastmesh1211-client element-click --title Calculator --name 7
fastmesh1211-client exec --stream python build.py
fastmesh1211-client upload big.zip 'D:\\tmp\\big.zip'   # resumable
fastmesh1211-client download 'D:\\tmp\\big.zip' big.zip  # resumable
```

Agent identity: `--agent-id` > `FASTMESH1211_AGENT_ID`.
Token resolution for the client: `--token` > `FASTMESH1211_TOKEN` >
`FASTMESH1211_TOKEN_FILE` > `~/.config/fastmesh1211/token.txt` > `./token.txt`
(legacy `MUSE_AGENT_*` variables and token path honoured as fallbacks).


## Effect verification

GUI/launch/type/element-click accept `verify: {kind, ...}` +
`verify_timeout` (seconds). The condition is polled locally on the
PC; the response carries `evidence: {effect_status:
confirmed|not_confirmed|violated|unknown|not_requested, condition,
observed, source, waited_ms}` and the same evidence lands on the
timeline. Kinds: `window_exists`, `window_gone`, `window_title`,
`element_exists`, `element_value_contains`/`text_present` (`text`),
`file_exists`, `file_hash` (`path`, `sha256`), `process_exists`
(`pid` or `name`). Without `verify`, plain clicks claim nothing
(`not_requested`); server default templates verify launch (window
appears), type (control value contains text), toggle element click
(property changes) and text-write (hash).

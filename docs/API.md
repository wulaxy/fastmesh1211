# FastMesh1211 API

**Device binding is the only authentication.** There is no
credential to present: an overlay device the owner has bound to
an agent (panel approval, below) authenticates by its source
IP. Unknown or pending devices can reach only
`POST /device/register` and `GET /device/status` — everything
else, `/health` included, refuses them. Identity is derived
from the binding, never from self-report. Configure
`FASTMESH1211_AGENT_ID` alongside the binding — it is sent as
`X-FastMesh-Agent-Id` and a mismatch with the bound agent is
rejected `403 AGENT_IDENTITY_MISMATCH`.
If `allowed_ips` is configured, other unbound source IPs get
`403` before anything else (owner-bound devices are allowlisted
by the binding itself).
Runtime `/docs`, `/redoc` and `/openapi.json` are disabled; this file is
the interface list, checked against live routes by tests.
Errors return `{"detail": ..., "code": ..., "message": ...}` (`detail`
keeps its historical shape; `code` is a stable machine-readable name).
An allowlisted but unbound source gets `401` with binding
guidance. JSON responses over 1KB are gzipped
when the client sends `Accept-Encoding: gzip` (streaming, screenshot
and file-download responses are exempt). Every response carries
`Server-Timing: app;dur=<ms>` / `X-FastMesh-Processing-Ms` (server
processing time to response start) and `X-FastMesh-Control-State` /
`X-FastMesh-Control-Epoch`, so tunnel latency can be decomposed and
the takeover epoch tracked without extra calls. Reuse one keep-alive
connection: over a relay tunnel a fresh connection costs an extra
handshake round trip (measured ~0.5s) on top of the request itself.

## Multi-agent identity, ownership, GUI lease

One agent, one bound device (or several): the panel Agent page
creates agents (tier `operate` / `readonly`) and approves device
bindings. Revoking an agent disables it and drops its bindings
immediately, no restart; only a fresh panel approval of a new
binding brings it back. History recorded under the removed
shared credential stays in the `legacy` bucket for display; it
cannot authenticate, receive mail, or be recreated.
- `GET /agents/me` → `{agent: {agent_id, display_name, tier,
  auth_method}, gui_lease}` — who I am; `auth_method` is always
  `device`
- `GET /agents` → registry + presence facts per agent: tier,
  enabled, bound device sources, `last_seen_at` (last real
  request — no heartbeat, no fake online), current task, GUI
  lease holder
- `GET /gui/lease` → current lease holder or null
- `POST /gui/lease/release` → release MY lease (agents cannot
  release each other's; owner force-releases in the panel)

**Device binding.** The device files
`POST /device/register {device_name?, agent_id?}` (the only
thing an unknown device can do, besides `GET /device/status`;
overlay/LAN sources only, rate-limited, pending rows capped and
expiring), the owner approves in the panel (bind to an existing
agent, or create the identity with capability checkboxes in the
same action), rejects (24h re-register cooldown, panel can
clear), or unbinds later. After approval, requests from that
source IP authenticate as the agent under the detailed-settings
capability / L3 / GUI lease / Operation rules
(`auth_method: "device"`); a mismatched `X-FastMesh-Agent-Id`
gets 403. Nothing is auto-bound. `GET /device/status` reports
the caller's own bound/pending/rejected/unknown state. Bound
devices are allowlisted by the binding itself. Binding events
are audited in the registry.
**Task ownership.** A protocol task is owned by its creator's
agent (`owner_agent_id` = `auth_principal`). Other agents may
read it but cannot advance it: update/complete/cancel,
writes carrying its id, mutating intents under it, and subtasks
under it all reject **before execution** with
`403 TASK_NOT_OWNED` (+ owner name, `do_not_retry`). Pre-0.10.34
tasks belong to the `legacy` bucket: idle over 1 hour, the system
archives them as `cancelled`
(`archive_reason: stale_historical`, `closed_by: system`); the
owner can close any task sooner from the panel timeline.
`claimed_actor_id` remains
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
pre-binding history stays in the `legacy` bucket, never guessed.

## Detailed settings (0.10.35)

**Detailed settings.** Each agent has an editable display name and
capability checkboxes, edited **only in the owner panel** (Agent
page → 详细设置） — there is no HTTP route for it, so an agent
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
`clipboard`, L3 needs `l3_request`). Rename is live: bubble, timeline and panel all
resolve the current display name. `GET /agents/me` and
`GET /agents` include `capabilities`, `expires_at`,
`allowed_ips`. Legacy identity keeps operate defaults.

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
  `X-FastMesh-Instance-Id`, recorded on operations/timeline.
  Since 0.10.38 the GUI lease binds actor+instance: another
  instance of the same agent conflicts (409 with holder
  instance); legacy clients without one refresh as before.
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
- `GET /snapshot` → lean one-request snapshot (implies
  health; do not chain `/health` + snapshot): foreground window
  only in `windows` + `window_count` (full list via
  `include=windows` or `detail=1`; `detail=low|standard|high`
  stays the screenshot tier), focus,
  control state (epoch), `desktop_state`, cursor, compact
  system summary (no disks/top_processes), compact
  `capabilities` (snapshot_include + intent_lanes only),
  `agent` (identity only; full record at `GET /agents/me`), `gui_lease`, derived `activity`, `exchange_dir` (shared folder for logs/agent files, owner-configurable in panel 设置),
  version. On demand: `include=elements,screenshot` (one-call
  observe; embedded screenshot is standard tier 960px q60,
  `detail=high` or explicit `max_width`/`quality` upgrades),
  `include=system_detail` (disks + top_processes),
  `include=capabilities` (full flag dict),
  `include=monitors`, `include=progress` (full progress;
  default `progress` piggyback is running-only, no output
  tails, no finished history), `events=N` (default 0; `events` key kept
  with empty recent list). JSON gzips from 512B;
  screenshot/download/stream paths never double-gzipped.
  No duplication: elements live once in
  `state_envelope.elements` (top-level `elements` is metadata:
  available/count/truncated/window) and the envelope does not
  repeat top-level control/desktop_state/gui_lease.
- `POST /wait` `{condition, timeout}` → long-poll a desktop
  condition server-side instead of polling round trips. Kinds:
  `window_exists` / `window_gone` / `window_title`
  (`title_contains`/`process`/`hwnd`), `element_exists`
  (`name`/`automation_id`/`control_type`, foreground window),
  `event` (`since`/`source`/`type`), `control_state` (`state`).
  Returns `{met, timed_out, waited_ms, window|element|events|control,
  state}`; timeout ≤120s.

## Operation protocol & intent lanes（摘要）

设计原则：受控写自动生成 Operation（执行前落盘，失败不执行）；Task
可选（子任务/长目标/主人可见进度），不会自动创建；`X-FastMesh-Task` /
`task_id` 校验严格（不存在 404 `TASK_NOT_FOUND`、他人 403
`TASK_NOT_OWNED`、终态 409 `TASK_TERMINAL`），不降级；`X-FastMesh-Intent`
可选。写响应带 `operation_id` 与精简 `result`；HTTP 200 只证明传输，
`verification_category` ∈ success/failed/unknown/
success_insufficient_verification/rejected；unknown 只留普通时间线日志，
不排队、不阻塞任务，`request_id` 幂等保留。Operations 自动按 30 分钟
空闲分组成 session（仅展示，不是 Task）。子任务用 `parent_task_id` +
`claimed_actor_id`（自报，仅追溯）；子任务未收尾时父任务 complete 返回
409 `CHILD_TASKS_OPEN`。

- `GET /protocol/operations?limit=&agent_id=&status=&session_id=` ·
  `GET /protocol/operations/{id}` · `GET /protocol/activity`
- `GET /protocol/sessions?limit=`（默认摘要，`detail=1` 含 operation_ids）
- `POST /protocol/tasks` `{title, requires_gui?, parent_task_id?,
  claimed_actor_id?, note?}` · `GET /protocol/tasks?limit=` ·
  `GET /protocol/tasks/{id}` · `POST /protocol/tasks/{task_id}/update` ·
  `POST /protocol/tasks/{task_id}/complete` ·
  `POST /protocol/tasks/{task_id}/cancel` · `GET /protocol/tree?limit=`
- `GET /timeline?limit=20`（默认瘦身行；`detail=1` 全量） ·
  `GET /protocol/stats`（默认摘要；`detail=1` 含 per_task/instances）
- `POST /protocol/usage`（宿主自报 token 账本，仅统计，不参与授权）

Intent lanes：按语义分 L1/L2/L3，分类在服务端；L1 小可逆
（`open_app_and_wait`/`focus_window`/`wait_for`/`observe_readonly`），L2
常规写（`fill_form` 不提交/`copy_reply`/`activate_element`），L3 高风险
（submit/pay/delete/send 等）升级主人面板确认，绑定精确参数哈希，单次
有效；无 HTTP 批准路由；任何车道都不需要 Task，未知 intent 默认拒绝。
详细契约见 [API-details.md](API-details.md)。

- `GET /intent/capabilities`（按需查询，不在默认流程）
- `POST /intent` `{intent, params, confirmation_id?, intent_text?}`
- `POST /intent/confirmations` · `GET /intent/confirmations/{id}`

## Observe / Act / Act Sequence（0.11.30 当前口径）

- `GET /observe?screenshot_tier=none|low|standard|high`：统一观察，回
  `state_envelope{snapshot_id,state_version,window,elements,status}` +
  元素 `element_ref`；截图默认不带。`/snapshot` 同样带 envelope。
- 语义过滤（可选，无过滤行为不变）：`role`/`name_contains`/`visible`/
  `enabled`，只回候选（带 `element_ref`）与 `matched`/`elements_total`；
  过滤结果不写差量基线。
- 差量：`?since=<snapshot_id>` 仅在基线连续时 `diff_mode=delta`
  （elements=upserts + `removed_keys`），否则全量 `reset=true`；SDK/MCP
  `observe()` 自动带基线，`since=""` 强制全量。
- 元素载荷瘦身：省略空值与默认值（enabled=true/offscreen=false/
  has_keyboard_focus=false/depth=0 读不到即按此理解）；长文本截 80 字符并
  附 `name_len`/`value_len`；`element_ref` 注册身份保留全文；`after`
  谓词白名单 visible/focused/text_contains，配合 `wait_ms` 本地等待；
  ref 过期 409 `STALE_ELEMENT`，不自动刷新。
- **L0 unchanged 探测（0.11.30）**：`GET /snapshot?probe=1&since=<id>`
  或 `GET /observe?probe=1&since=<id>`（SDK `snapshot(probe=True)` /
  `observe(probe=True)` 自动续用上次基线）。当桌面核心状态
  （前台窗口/光标/control epoch/租约/活动/运行任务/最新事件 id）与元素树
  均未变化时，只回约 250B：
  `{ok, version, unchanged:true, snapshot_id, control:{state,epoch,...},
  state_envelope:{snapshot_id, base_snapshot_id, diff_mode:"unchanged",
  elements:[]}}`；任何变化、基线过期或身份不符回完整响应/差量。
  返回的新 `snapshot_id` 可继续作为下一次 probe 基线。
- **工具结果生命周期（0.11.30）**：`GET /observe?brief=1` 与
  `POST /screenshot?brief=1` 把完整 JSON/图片存服务端（TTL 10 分钟、
  仅创建者 Agent 可读、最多 128 条/48MB），响应只回紧凑摘要 +
  `result_id`（含 `result_bytes`/`result_type`/`recovery`）；需要
  细节时 `GET /results/{result_id}` 取回（JSON 原样或图片字节）。
  SDK `observe(brief=True)` / `screenshot(brief=True)` / `result(id)`，
  MCP `result_get(result_id)`。brief 结果不推进客户端元素基线。
- `POST /act {action:click|type|key|element_click|element_focus,...}`：
  回 `executed`/`effect` + envelope；带 `since` 时附动作后元素差量（不
  带 `since` 不走查）。element_click/focus 可按
  name/automation_id/control_type 直达：唯一匹配执行，多匹配 409
  `AMBIGUOUS_TARGET` 回候选。
- `POST /act/sequence {steps, depends_on_ui, request_id, since}`：一趟
  执行的受限复合序列（≤20 步，总等待预算 30s，无循环/分支/任意表达式）。
  步骤可为：
  - 动作步 `click|type|key|element_click|element_focus`（`element_click`
    选择器即 find+click；`after`+`wait_ms` 守卫，`depends_on_ui` 要求
    前一步有 `after` 守卫）；
  - `wait` 步 `{action:"wait", condition:{...}, timeout?}`，condition
    同 `POST /wait`（window_exists/window_gone/window_title/
    element_exists/event/control_state），默认 10s、上限 30s，超时停在该步
    返回 `code=WAIT_TIMEOUT` + `stopped_at`；
  - `verify` 步 `{action:"verify", after:{...}, wait_ms?}`，对 after
    谓词本地等待（`wait_ms` 毫秒，0=检查一次），未确认停在该步返回
    `code=VERIFY_NOT_CONFIRMED`。
  每步重新校验能力/租约/fencing 并记 Operation；失败即停并回
  `completed`/`stopped_at`/`reason`/`results`；`request_id` 去重，
  整条永不重放；`since` 仅在序列结束后回一次差量 envelope。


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
- `GET /protocol/stats` also carries `observe_stats`:
  per-agent observe counts by mode (full/delta/filtered/reset),
  elements returned/total, element payload bytes, screenshots,
  delta hit rate — the server-side token ledger; and `usage_stats`:
  host-reported model usage + wait_events vs poll_events counters.
- `POST /protocol/usage` → host reports `{input_tokens,
  cached_tokens, output_tokens, task_id, model}` (non-negative ints,
  self-reported for the ledger only, never used for auth/scoring).
  Aggregated in `usage_stats.per_task` for acceptance baselines.
- `GET /progress` → `{running[], running_count, recent_finished[]}`:
  long-exec progress in one call (elapsed, last-activity age,
  running output tail, `stuck_suspected` after 60s silence;
  finished entries never carry tails). Snapshot piggyback
  `progress` is slim by default (running only, no tails/history);
  `include=progress` restores the full shape. `POST /exec`
  also accepts `command` (shell string) instead of program/args.
- `GET /tasks/{task_id}?wait=0` → status, return code, stdout/stderr
  (head+tail ~2KB each inline, `stdout_truncated`/
  `stderr_truncated`, `stdout_lines`/`stderr_lines` totals,
  `stdout_file`/`stderr_file` full-output paths), pid, timestamps,
  `request_id`, `latest_seq`. Same shaping on `POST /exec` inline
  results. `wait>0` (≤120) long-polls until finished. Tasks
  persist across restarts.
- `GET /tasks/{task_id}/output?stream=stdout|stderr` → full
  untruncated output as text/plain (fetch only when the clipped
  middle matters; or read `stdout_file`/`stderr_file`).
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

- `POST /screenshot?format=jpeg|png&detail=&quality=&max_width=&monitor=&x=&y=&width=&height=`
  Dual tier (0.10.39): standard default max_width=960,
  quality=60; `detail=high` = full resolution quality=85;
  explicit `quality`/`max_width` always win over the tier.
  Crop is unchanged (no default resize/quality change on a
  cropped region; crop params together). `monitor=0` all
  combined, `1` primary. Snapshot-embedded screenshot uses
  the same tiers.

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
- Virtual clipboard (0.10.43, per-agent, prefer this): `GET /clipboard/virtual`
  own slot · `POST /clipboard/virtual` `{text}` · `DELETE /clipboard/virtual`
  · `POST /clipboard/virtual/paste` `{expected_epoch?}` types own virtual
  text via temporary system swap, owner clipboard restored. Isolated per
  agent, persistent, 128k char limit, `clipboard` capability (paste also
  `desktop_gui`). copy_reply stores into caller's virtual slot too.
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

The top bubble body shows only responsible agent and a short
sanitized task/intent label (e.g. `Muse · 子代理·面板优化`); elapsed
time sits astride a break in the top border line and the current
operation astride a symmetric break in the bottom line; hidden when idle. Paths, URLs, percentages
and secret-looking values never enter the bubble. Priority:
controlling desktop > waiting owner/L3 > anomaly
> subagent > normal > stale. Two independent colour channels: the
left dot is task status (green running, blue waiting, red
blocked/failed, gray stale); the border and
background tint are app status (blue normal, green
recovered/available, red paused/error/takeover-locked). A blue halo breathes around the bubble only during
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
- `POST /events/ingest` → for hook scripts on this machine only:
  loopback or the bind address itself, no credential; exempt
  from the IP allowlist, rate-limited, body capped at 256KB. Hooks that cannot reach HTTP (sandbox)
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
client = FastMesh1211Client("http://127.0.0.1:8001")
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
fastmesh1211-client screenshot shot.jpg  # standard tier; --detail high upgrades
fastmesh1211-client launch notepad.exe --wait-title Notepad
fastmesh1211-client elements --process notepad.exe
fastmesh1211-client element-click --title Calculator --name 7
fastmesh1211-client exec --stream python build.py
fastmesh1211-client upload big.zip 'D:\\tmp\\big.zip'   # resumable
fastmesh1211-client download 'D:\\tmp\\big.zip' big.zip  # resumable
```

Compact connector-style commands (default compact text; `--json`
one-line shaped JSON; `--raw` full server JSON). In an AgentKit
run the bundled `cli.py` by its full path; never assume PATH:

```bash
python "<kit-dir>/cli.py" snapshot [--detail] [--json|--raw]
python "<kit-dir>/cli.py" observe [keyword] [--no-state] [--json|--raw]
python "<kit-dir>/cli.py" act payload.json [--delta] [--no-state] [--json|--raw]
python "<kit-dir>/cli.py" act-sequence steps.json [--delta] [--no-state] [--json|--raw]
```

- `snapshot`: version, foreground window title/process, epoch, lease
  holder, activity, window_count; `--detail` adds capabilities/system/
  exchange; one request, no health chain.
- `observe [keyword]`: keyword = semantic filter (`name_contains`) →
  matched/total + up to 20 candidates ref/name/role/enabled/rect;
  no keyword = delta using a per-agent+session state file
  (`FASTMESH1211_SESSION`, default `main`; atomic write; baseline reset
  updates itself; `--no-state` disables), screenshot off.
- `act` / `act-sequence`: JSON from file or stdin (`-`), auto request_id,
  output executed/effect/epoch/new snapshot_id only; `--delta` adds the
  element delta.
- Errors: one line `{"code","recovery"}` on stderr, non-zero exit;
  timeout/unknown returns request_id (+task_id) and recovery, no
  automatic retry.

Agent identity: env `FASTMESH1211_URL` + `FASTMESH1211_AGENT_ID`
(legacy commands also accept `--agent-id`). No credential options
exist; the device must be owner-bound.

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

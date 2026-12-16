# FastMesh agent details (on demand)

Load only when the mandatory core (`SKILL.md`) is not enough.
API truth: `docs/API.md`. Full guide: `docs/AGENTS.md`.

## Round trips: before / after (0.10.39)

Each tunnel round trip ≈0.85s median; bytes dominate screenshots.

| Flow | Before | After |
|---|---|---|
| Start GUI work | health + snapshot + elements + screenshot = 4 | `observe()` / snapshot `include=elements,screenshot` = 1 |
| Check mailbox | separate inbox poll = 1 | piggybacked `mailbox_unread` (snapshot field + `X-FastMesh-Mailbox-Unread` header) = 0 |
| Fast exec | POST + poll task = 2 | `wait_seconds` inline = 1 |
| Verify after act | separate verify call | default templates + `verify=` in the same request = 0 extra |
| Timeline review | 20 rows ≈63KB full evidence | slim rows ≈4–6KB; full evidence by operation id / `detail=1` |
| Screenshot | full-res q80 ≈174KB | standard 960px q60; `detail=high` only when unreadable |
| Snapshot | disks/top_processes/monitors/events/capabilities always | lean default; `include=system_detail,capabilities,monitors`, `events=N` on demand |

JSON responses gzip from 512B (images/downloads/streams never
double-gzipped). Write responses carry slim `result` +
`mailbox_unread`; full dimensions via `?detail=1` or
`X-FastMesh-Detail: full`.

## GUI workflow details

1. Snapshot/observe first. Locked/secure desktop: stop, ask.
2. Find window (`windows` in snapshot, or `GET /gui/windows`),
   focus it (`focus_window` intent or `POST /gui/focus`).
3. Prefer UIA elements (`elements`, `element_click/focus`:
   404 absent, 409 ambiguous with candidates, 403 elevated).
   Screenshot coordinates are the fallback; crop when possible
   (crop geometry/quality unchanged by tiers).
4. One step, verify (elements/screenshot/`verify={kind:...}`),
   next. Deterministic runs: one `sequence` (all ops validated
   upfront; takeover aborts rest, reports `stopped_at`;
   `request_id` retry returns original outcome, never re-runs;
   `unknown` = service died mid-op, re-observe first).
5. Wait with `wait_for` long-poll (window/element/event/
   control), never polling loops.
6. Restore focus/clipboard, close test windows you opened.
   Coordinates are physical pixels.

Reading a chat app's reply: `copy_reply` intent (scroll to
reply bottom first if needed) — clicks copy, returns full
text, restores clipboard only if unchanged. Don't select-all
or read content off screenshots.

## Commands and files

- `exec`: no shell, `{program, args, cwd, timeout, detached,
  request_id, wait_seconds}`. Detached/`launch` for GUI or
  long-lived programs. Nonzero exit = execution failed even on
  HTTP 200. `request_id` same payload returns existing task,
  different payload 409.
- Long live output: `exec_stream` NDJSON with `seq`;
  reconnect with same `request_id` + `after_seq` to resume
  without re-running. Without request_id, disconnect kills it.
- Text: `text_read` (sha256) → edit → `text_write` with
  `expected_hash`. Small binary: upload/download (gzip=1);
  batches: archive; medium: resumable chunked upload + Range
  download (client `upload`/`download`). Large: PC downloads
  itself or owner-approved object-storage link. Never parallel
  tunnel transfers.
- Processes: list, kill by pid+create_time only (never name).
- Destructive/irreversible: ask owner first, prefer reversible.

## Mailbox, delegation, detailed settings

Two daily actions: `mailbox_send(to, body)` /
`mailbox_receive(ack_ids=[last batch ids])` (confirm read +
current inbox in one call; receiving alone marks nothing).
type/task_id optional. Store-and-forward: send proves
**stored**, never delivered. Owner sees all; secret-looking
text redacted server-side, never mail secrets. Panel md export
is a non-authoritative snapshot. Old ack endpoint deprecated.
Four-word replies: 收到 read/no commitment, 接受 started,
完成 done+result, 卡住 blocked+reason; ack ≠ acceptance.
Delegation offers a child task owned by the recipient
(`offered` until accepted; decline needs reason; parent
blocks until child finishes; GUI delegation needs the
recipient's desktop_gui capability). Detailed settings (display
name, capability checkboxes) is owner panel-only; device
binding is the only auth; `agent_me` shows yours.

## Recovery details

- Unreachable: check overlay tunnel first. Service down + SSH:
  `schtasks /run /tn FastMesh1211` (tray mode, no window pop),
  wait, re-probe snapshot. Desktop window close only
  minimises to tray; tray 退出 stops the service.
- 401/403: device not bound (register + wait for panel
  approval), allowlist, or identity mismatch. Stop, report.
- Input refused with a window foreground: probably elevated;
  ask owner to minimise it or click target first.
- Takeover bubble is capture-excluded (invisible in UU etc.):
  `request_resume` pops a capture-visible allow/deny dialog;
  denied cooldown 5 min, dismissed 60s.
- File/exec/read-only still work while takeover-paused and
  carry control-state headers; never use them to circumvent
  the pause (e.g. launching GUI via exec).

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

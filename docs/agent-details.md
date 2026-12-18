# FastMesh agent details (on demand)

Load only when the mandatory core (`SKILL.md`) is not enough.
API truth: `docs/API.md`. Full guide: `docs/AGENTS.md`.

## Round trips: before / after (0.10.39)

Each tunnel round trip ≈0.85s median; bytes dominate screenshots.

| Flow | Before | After |
|---|---|---|
| Start GUI work | health + snapshot + elements + screenshot = 4 | `observe()` elements-only = 1; screenshot on demand |
| Fast exec | POST + poll task = 2 | `wait_seconds` inline = 1 |
| Verify after act | separate verify call | default templates + `verify=` in the same request = 0 extra |
| Timeline review | 20 rows ≈63KB full evidence | slim rows ≈4–6KB; full evidence by operation id / `detail=1` |
| Screenshot | full-res q80 ≈174KB | elements first, no shot; then low 640/q50 or ROI crop → standard 960/q60 → high only when unreadable |
| Snapshot | disks/top_processes/monitors/events/capabilities always | lean default; `include=system_detail,capabilities,monitors`, `events=N` on demand |

JSON responses gzip from 512B (images/downloads/streams never
double-gzipped). Write responses carry slim `result`; full dimensions via `?detail=1` or
`X-FastMesh-Detail: full`.

## GUI workflow details

1. Snapshot/observe first. Locked/secure desktop: stop, ask.
2. Find window (`windows` in snapshot, or `GET /gui/windows`),
   focus it (`focus_window` intent or `POST /gui/focus`).
3. Elements first (`elements`, `element_click/focus`: 404 absent,
   409 ambiguous with candidates, 403 elevated) — no screenshot
   while UIA can answer. Screenshot only for canvas/game/image
   or visual confirmation, ladder: low tier (640/q50) or ROI
   crop (`roi=x,y,w,h`) → standard (960/q60) → high only when
   unreadable. Coordinates are the last fallback.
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

- Batch first: ≥3 deterministic steps, repeated probes, or
  file+exec mixes go in ONE script / `exec` / `sequence` /
  `act_sequence` round trip that prints a compact summary
  (counts, diffs, exit codes, tail) — never call-by-call with
  raw dumps in between. Split only where a result decides the
  next step or an L3/destructive gate sits.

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

## Detailed settings

Display name and capability checkboxes are owner panel-only;
device binding is the only auth; `agent_me` shows yours.
Denied capability = 403, ask the owner, never bypass.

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

**Exchange**: own `exchange/<agent id>/{build,deploy,transfer,tmp,agentkit}`
on the PC (from `exchange_dir`) + mirrored locally; collaboration
in `exchange/shared/` labelled for whom; don't touch others' folders.


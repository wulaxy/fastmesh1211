<!-- One source for every AgentKit. Sections render by module:
common + the modules the owner granted at binding. Edit here,
then run agentkit/render.py. Never hand-edit rendered kits. -->
<!-- module:common -->
# FastMesh1211

Operate the owner's Windows PC over a private overlay.
Env only: `FASTMESH1211_URL`, `FASTMESH1211_AGENT_ID`; no credential.
Register: `POST /device/register` (device name + agent id) → owner
approves; pending `GET /device/status`; rejected: stop, ask owner,
no retry-loop/id reuse. 403: check config, ask
owner, never bypass. Verify `GET /agents/me`. Start with one `snapshot`
(implies health; no health+snapshot chain). Events: `wait_event` / `GET /events/wait`
(since=last id), never poll `/events`.

CLI (bundled, full path; no PATH assumption)
`cli.py`+`client.py` ship stdlib-only; call `cli.py` by absolute path:
 python "<kit-dir>/FastMesh-AgentKit-GUI/cli.py" snapshot --json
 python "<kit-dir>/.../cli.py" observe ["keyword"] [--json]
 python "<kit-dir>/.../cli.py" act-sequence steps.json [--json]
Default compact; `--json` one-line JSON; `--raw` full.
`snapshot --detail` adds capabilities/system/exchange. `observe` no
keyword = delta via per-agent+session state file (`FASTMESH1211_SESSION`,
default main; `--no-state` disables; reset updates state); keyword =
matched/total + ≤20 candidates (ref/name/role/enabled/rect), no
screenshot. `act`/`act-sequence` read JSON file or stdin (`-`),
auto-add request_id, return only executed/effect/epoch/new
snapshot_id (`--delta` adds delta). Errors: one line code+recovery,
exit non-zero; timeout/unknown: request_id (+task_id) + recovery,
no retry.

Unreachable = check overlay, no tight retry, ask owner.
Writes auto-record an Operation; small ops use `intent` L1/L2;
submit/pay/delete/send = L3 owner approval bound to exact params.
Task only for subtask/long/owner-visible; wrong id rejected, never
downgraded. HTTP 200 != success; unknown result: observe actual
UI/file, never blind-retry. Follow recovery; ask before destructive
acts. Optional `set_intent`. Work area: `exchange/<your agent id>/`,
shared files `exchange/shared/` labelled for whom; never touch
another agent's folder.
<!-- /module -->
<!-- module:gui -->
## GUI

CLI: run bundled cli.py by full path (no PATH assumption).
Elements before pixels: `observe` while UIA answers.
No keyword = delta via state file; reset returns full + updates
state. Keyword = semantic filter (role/name_contains/visible/enabled).
Screenshot only if UIA insufficient: low (640/q50) or ROI crop
`roi=x,y,w,h`, then standard (960/q60), high if unreadable. Brief
result → result_id; fetch later.
Act by element_ref, pass expected_epoch; stale ref = re-observe.
Selector (name/automation_id/control_type) skips observe; unique
executes, ambiguous gives candidates, never guess.
Act returns post-act delta; no follow-up observe. Verify effect;
never type blind, confirm focus first. Multi-step: one `act_sequence`
— find+click, wait(condition), verify(after); guards, fail-stop,
never replay. Else one `wait_for`, no polling.
`intent` L1: open_app_and_wait/focus_window/wait_for/observe_readonly;
L2: fill_form (never submits)/copy_reply/activate_element. Generic
click/type never L1. Chat reply: copy_reply, not select-all/OCR.
409 GUI_BUSY: lease held; wait, re-observe; never retry-loop. 423 USER_TAKEOVER: stop GUI input, wait resume, re-observe,
never reuse old coordinates. Locked/UAC: stop, ask owner, never
bypass. Elevated window blocks input (UIPI): ask owner to minimize.
Close = WM_CLOSE, not kill; guard window actions with pid/process.
Clipboard: own virtual slot; borrow system only briefly, restore.
<!-- /module -->
<!-- module:shell -->
## Shell: exec

`exec` runs a program directly, no shell interpolation:
pass argv, not a command string to be parsed. `request_id`
makes retries safe (same id + different payload = 409).
`wait_seconds` waits inline for fast commands; detached for
GUI/long-lived processes. Output returns head+tail; exit code
and output are the evidence, no screenshot needed.

Batch: 3+ deterministic steps, repeated probes, or mixed
work = ONE script in one round trip printing a compact
summary (counts/diffs/exit codes/tail), never call-by-call
raw dumps. Create your `exchange/<agent id>/` folders
(build/deploy/transfer/tmp/agentkit) here if missing.

Processes: list first; kill needs pid + create_time, never
by name. Ask owner before deleting, overwriting, installing,
or system changes. Service down and you have SSH: wake with
`schtasks /run /tn FastMesh1211`, then re-probe once.
<!-- /module -->
<!-- module:fs -->
## Files: file

`file` actions: list/read/write/stat/download. Read returns
sha256; write back with `expected_hash` so a concurrent edit
fails instead of being clobbered. Writes are atomic;
`request_id` makes retries safe. Prefer structured file ops
over constructing command lines for editing.

Small binary: base64 up/download. Large files never go
through the tunnel in parallel: resumable transfer or an
owner-approved link, and the PC downloads internet files
itself. Ask owner before deleting or overwriting.
Create your `exchange/<agent id>/` folders
(build/deploy/transfer/tmp/agentkit) here if missing.
<!-- /module -->

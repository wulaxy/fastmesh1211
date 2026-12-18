<!-- One source for every AgentKit. Sections render by module:
common + the modules the owner granted at binding. Edit here,
then run agentkit/render.py. Never hand-edit rendered kits. -->
<!-- module:common -->
# FastMesh1211

Operate the owner's Windows PC over a private overlay network.
Config is env only: `FASTMESH1211_URL`, `FASTMESH1211_AGENT_ID`.
No credential exists: join the overlay, `POST /device/register`
with your device name + agent id, owner approves in the panel,
then connect as that agent. Pending = register/status only
(`GET /device/status`); rejected = stop, ask owner, never
re-register in a loop, never claim another id. Id/binding
mismatch or ungranted capability = 403: check config, then ask
owner; never bypass. Verify identity with `GET /agents/me`.

Start with `GET /snapshot` (implies health; never chain a
health check first). One keep-alive connection; unreachable =
check overlay, no tight-loop retry, ask owner to wake service.

Writes auto-record an Operation; no registration ceremony.
Small ops use `intent` L1/L2. Submit/pay/delete/send = L3:
owner panel approval bound to exact params, no self-approve.
Explicit Task only for subtask/long/owner-visible work; wrong
task_id is rejected, never downgraded. Read the slim result:
HTTP 200 is not success. Unknown outcome =
needs_reconciliation: check reality, confirm/void, never
blind-retry. Errors carry a recovery line: follow it.
Ask before destructive actions; restore what you changed.
Optional one-line `set_intent` names you on the owner's bubble.

Work area: `exchange/<your agent id>/` on the PC, mirrored on
your machine; shared work in `exchange/shared/` labelled for
whom; never touch another agent's folder.
<!-- /module -->
<!-- module:gui -->
## GUI: observe / act / act_sequence / intent / wait_for

Elements before pixels: `observe` (no screenshot) while UIA can
answer. Repeat observe auto-deltas against the last baseline
(changed only + removed_keys); `since=""` forces full when the
baseline left context. Known target: filter first
(role/name_contains/visible/enabled) and read candidates only.
Screenshot only when UIA is insufficient or the visual is the
point: low (640/q50) or ROI crop `roi=x,y,w,h`, then standard
(960/q60), high only if unreadable.

Act by element_ref, pass `expected_epoch`; stale ref =
re-observe. Clear target: act by selector
(name/automation_id/control_type) and skip observe; unique
match executes, ambiguous returns candidates, never guess.
Act returns the post-act delta: no follow-up observe. Verify
the effect in the result; never type blind, confirm focus
first. Deterministic multi-step GUI work: one `act_sequence`,
after-guards on steps that depend on a UI change, fail-stop,
never replay a sequence. Waits: one `wait_for` long-poll,
never polling loops.

`intent` lanes: L1 open_app_and_wait/focus_window/wait_for/
observe_readonly; L2 fill_form (never submits)/copy_reply/
activate_element. Generic click/type is never L1. Reading a
chat reply: copy_reply, not select-all or screenshot OCR.

409 GUI_BUSY: another agent holds the lease; do other work or
wait, then re-observe; never retry-loop. 423 USER_TAKEOVER:
owner holds the desktop; stop GUI input, wait for resume,
re-observe, never reuse old coordinates. Locked/secure
desktop or UAC: stop and ask owner, never bypass. Elevated
foreground window blocks input (UIPI): ask owner to minimize
it. Window close is WM_CLOSE, not kill; guard window actions
with expected pid/process against handle reuse.

Clipboard: use your own virtual slot (`/clipboard/virtual`);
borrow the system clipboard only briefly and restore it.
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

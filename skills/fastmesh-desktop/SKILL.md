---
name: fastmesh-desktop
description: Observe and operate the owner's Windows desktop via FastMesh.
---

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

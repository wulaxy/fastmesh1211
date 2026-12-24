---
name: fastmesh-desktop
description: Observe and operate the owner's Windows desktop via FastMesh.
---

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

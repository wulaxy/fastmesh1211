---
name: fastmesh-desktop
description: Observe and operate the owner's Windows desktop via FastMesh. Use for screenshots, clicking, typing, windows, GUI apps, and user-takeover recovery.
---

# FastMesh Desktop

Small ops: use `intent` lanes first — L1 open_app_and_wait /
focus_window / wait_for / observe_readonly need no task ceremony
(server auto-records Operation + verify + diff); L2 fill_form
(never submits) / copy_reply (clipboard sequence guard) /
activate_element need a task; submit/pay/delete/send semantics
escalate L3 (owner panel confirmation, exact-params bound).
Generic click/type are never L1.
Loop for the rest: register task (`protocol_task` start) → observe structured
first (`snapshot` include=elements; screenshot is fallback, it is
the slowest step) → act with a postcondition (`verify={kind:...}`)
→ read `evidence.effect_status` → adjust or stop and report.
`not_confirmed`/`violated`/`unknown` is not success and enters
needs_reconciliation: do NOT blindly retry (the action may have
landed) — observe structured state, then confirm/void the
execution; task completion is blocked until resolved. Strict
admission rejects unregistered writes (428) before execution.
click/type accept `request_id` for safe retries (24h, SDK
auto-generates). 423 USER_TAKEOVER = owner holds desktop (wait
for resume, lease revoked); 409 GUI_BUSY = another AGENT holds
the GUI lease (response names holder agent+task; lease idle
5 min auto-releases; `release_gui_lease` frees your own) — do
non-GUI work or wait + re-observe snapshot. do_not_retry both,
never retry-loop. Tasks are owned by their creator agent:
writing under another agent's task = 403 TASK_NOT_OWNED.

- Prefer `elements`/`element_click` over coordinates.
- Pass `expected_epoch` from snapshot on GUI ops.
- Default verification is on: launch waits for window, type checks
  control value, toggle checks property change. Plain `click`
  claims nothing unless you pass `verify`.
- Reading a chat app's reply: `intent` copy_reply (scroll to the
  reply bottom first if needed) — it clicks the copy button,
  returns full text, restores clipboard only if unchanged.
  Don't select-all or read content off screenshots.
- Details: references/observe.md, references/interaction.md,
  references/wait-takeover.md, references/windows.md.
- Bubble names the operating agent by its current display
  name (panel rename applies live). GUI work needs the
  desktop_gui capability on your identity card.

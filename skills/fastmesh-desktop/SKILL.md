---
name: fastmesh-desktop
description: Observe and operate the owner's Windows desktop via FastMesh. Use for screenshots, clicking, typing, windows, GUI apps, and user-takeover recovery.
---

# FastMesh Desktop

Loop: register task (`protocol_task` start) → observe structured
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
for resume); 409 GUI_BUSY = another task holds it (wait,
re-observe snapshot) — do_not_retry both, never retry-loop.

- Prefer `elements`/`element_click` over coordinates.
- Pass `expected_epoch` from snapshot on GUI ops.
- Default verification is on: launch waits for window, type checks
  control value, toggle checks property change. Plain `click`
  claims nothing unless you pass `verify`.
- Reading a chat app's reply: scroll to the bottom of the reply,
  click its copy button, read clipboard for the full text. Don't
  select-all or read content off screenshots. Restore clipboard.
- Details: references/observe.md, references/interaction.md,
  references/wait-takeover.md, references/windows.md.

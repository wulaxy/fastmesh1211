---
name: fastmesh-desktop
description: Observe and operate the owner's Windows desktop via FastMesh. Use for screenshots, clicking, typing, windows, GUI apps, and user-takeover recovery.
---

# FastMesh Desktop

Loop: register task (`protocol_task` start) → observe structured
first (`snapshot` include=elements; screenshot is fallback, it is
the slowest step) → act with a postcondition (`verify={kind:...}`)
→ read `evidence.effect_status` → adjust or stop and report.
`not_confirmed`/`violated` is not success; retry with a cap, then
report the blocker instead of looping.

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

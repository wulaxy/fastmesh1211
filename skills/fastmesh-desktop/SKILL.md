---
name: fastmesh-desktop
description: Observe and operate the owner's Windows desktop via FastMesh. Use for screenshots, clicking, typing, windows, GUI apps, and user-takeover recovery.
---

# FastMesh Desktop

No registration ceremony (0.10.38): every write auto-records an
Operation server-side before execution. Small ops: `intent`
lanes first — L1 open_app_and_wait/focus_window/wait_for/
observe_readonly, L2 fill_form (never submits)/copy_reply
(clipboard guard)/activate_element, no lane needs a Task;
submit/pay/delete/send escalates L3 (owner panel confirmation,
exact-params bound). Generic click/type are never L1. Explicit
Task only for delegation/long/owner-visible work; wrong task_id
is rejected, never downgraded. Optional `set_intent` for bubble.
Loop: observe in ONE call (`observe` / snapshot
include=elements,screenshot, standard screenshot 960px q60;
detail=high only when unreadable; snapshot implies health) → act (add `verify={kind:...}` for semantic
postconditions; default templates already run) → read
`verification_category` in the slim `result` → adjust/stop.
Full evidence: detail=1 / operation by id. Timeline/stats
slim by default. Unknown
enters Operation needs_reconciliation and blocks replay of that
operation only: observe, then confirm/void via `reconcile`,
never blindly retry.
click/type accept `request_id` for safe retries (24h, SDK
auto-generates). 423 USER_TAKEOVER = owner holds desktop (wait
for resume, lease revoked); 409 GUI_BUSY = another agent/instance holds
the GUI lease (names holder agent+instance; lease idle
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
  desktop_gui capability on your detailed settings.

虚拟剪贴板：优先用自己的 `/clipboard/virtual`（SDK virtual_clipboard_*），不碰主人系统剪贴板；paste 临时借用后恢复。copy_reply 自动存入自己的虚拟槽。

## 0.10.44
Observe once (envelope+element_refs, screenshot on demand),
act by element_ref with after-predicate; stale ref = re-observe.

0.10.45: observe(since=snapshot_id) delta or full+reset; act_sequence homogeneous steps, depends_on_ui needs prev after guard, fail-stop never replay; MCP core verbs observe/act/act_sequence/intent/wait_for/exec/file/mail.

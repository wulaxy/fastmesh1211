---
name: fastmesh-setup
description: Install, connect, update or troubleshoot FastMesh access to the owner's PC.
---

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

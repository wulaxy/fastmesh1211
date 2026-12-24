---
name: fastmesh-setup
description: Install, connect, update or troubleshoot FastMesh access to the owner's PC.
---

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

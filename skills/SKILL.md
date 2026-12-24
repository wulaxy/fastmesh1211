---
name: fastmesh1211
description: Operate the owner's Windows PC via FastMesh1211 (private HTTP/MCP), granted modules only.
---

# FastMesh1211

Load the sub-skill for what you need: `fastmesh-setup`
(install/connect/troubleshoot), `fastmesh-desktop` (GUI/events),
`fastmesh-host-io` (exec/files). Single source: `agentkit/SOURCE.md`.

Core rules: env `FASTMESH1211_URL` + `FASTMESH1211_AGENT_ID`, no
credential; `POST /device/register` → owner approves →
`GET /snapshot`. Bundled CLI by full path (no PATH assumption):
`python "<kit-dir>/cli.py" snapshot --json`. Writes auto-record an
Operation; read slim result (HTTP 200 != success). Wait for local
events with `wait_event` / `GET /events/wait`, never poll `/events`.

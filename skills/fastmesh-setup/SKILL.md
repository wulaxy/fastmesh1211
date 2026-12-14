---
name: fastmesh-setup
description: Install, connect, update or troubleshoot FastMesh access to the owner's PC. Use when setting up MCP/skills, checking connectivity, or the service is unreachable.
---

# FastMesh Setup

- Config from env only: `FASTMESH1211_URL`, `FASTMESH1211_TOKEN`
  (full machine control; header only, never log/echo/URL).
- Same overlay network required. First call `health`, then
  `protocol_task(action="start", title=...)` per owner request.
- AgentKit: read `START-HERE.md`, run `install.py` (merges MCP
  config, never overwrites, token not in package).
- Unreachable: check tunnel first, don't tight-loop retry.
  Service down + SSH available: wake via scheduled task, re-probe.
- 401/403: token/allowlist; stop and tell the owner.
- Locked/secure desktop: stop and ask; never bypass UAC/lock.

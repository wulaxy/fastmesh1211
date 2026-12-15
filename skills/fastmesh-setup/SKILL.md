---
name: fastmesh-setup
description: Install, connect, update or troubleshoot FastMesh access to the owner's PC. Use when setting up MCP/skills, checking connectivity, or the service is unreachable.
---

# FastMesh Setup

- Config from env only: `FASTMESH1211_URL`, `FASTMESH1211_TOKEN`
  (YOUR OWN per-agent token, `fm_<agent-id>_…`; full machine
  control; header only, never log/echo/URL) and
  `FASTMESH1211_AGENT_ID` (must match your token; mismatch = 403).
  Identity comes from the token — verify with `agent_me` /
  `GET /agents/me`. Never borrow another agent's token.
- Same overlay network required. First call `snapshot`
  (implies health; no health+snapshot chain), `agent_me`
  only to confirm identity. No registration ceremony (0.10.38): writes
  auto-record an Operation server-side; explicit Task only for
  delegation/long/owner-visible work.
- AgentKit: read `START-HERE.md`, run `install.py` (merges MCP
  config, never overwrites, token not in package).
- Unreachable: check tunnel first, don't tight-loop retry.
  Service down + SSH available: wake via scheduled task, re-probe.
- 401/403: token/allowlist; stop and tell the owner.
- Locked/secure desktop: stop and ask; never bypass UAC/lock.
- Identity card (0.10.35): display name, capability checkboxes,
  optional expiry/IP binding — owner-panel only, no HTTP edit.
  `agent_me` shows your capabilities; 403 CAPABILITY_DENIED
  means the owner hasn't granted it — ask, don't bypass.
  Expired/IP-mismatched token = 401 like a bad token.

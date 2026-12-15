---
name: fastmesh-setup
description: Install, connect, update or troubleshoot FastMesh access to the owner's PC. Use when setting up MCP/skills, checking connectivity, or the service is unreachable.
---

# FastMesh Setup

- Config from env only: `FASTMESH1211_URL` +
  `FASTMESH1211_AGENT_ID` (must match your identity; mismatch =
  403), plus one credential: device binding (0.10.46, overlay
  device: `register_device()` / POST /device/register, owner
  approves in panel, then no token; `/device/status` checks
  bound/pending/rejected) or `FASTMESH1211_TOKEN` (YOUR OWN
  per-agent token, `fm_<agent-id>_…`; full machine control;
  header only, never log/echo/URL). Identity comes from the
  credential — verify with `agent_me` / `GET /agents/me`
  (auth_method token/device). Never borrow another agent's.
- Same overlay network required. First call `snapshot`
  (implies health; no health+snapshot chain), `agent_me`
  only to confirm identity. No registration ceremony (0.10.38): writes
  auto-record an Operation server-side; explicit Task only for
  delegation/long/owner-visible work.
- AgentKit: read `START-HERE.md`, run `install.py` (merges MCP
  config, never overwrites, token not in package).
- Unreachable: check tunnel first, don't tight-loop retry.
  Service down + SSH available: wake via scheduled task, re-probe.
- 401/403: token/allowlist/binding; unbound device registers
  once and waits for panel approval, rejected device stops —
  tell the owner, never guess tokens or retry-loop.
- Locked/secure desktop: stop and ask; never bypass UAC/lock.
- Identity card (0.10.35): display name, capability checkboxes,
  optional expiry/IP binding — owner-panel only, no HTTP edit.
  `agent_me` shows your capabilities; 403 CAPABILITY_DENIED
  means the owner hasn't granted it — ask, don't bypass.
  Expired/IP-mismatched token = 401 like a bad token.

---
name: fastmesh-setup
description: Install, connect, update or troubleshoot FastMesh access to the owner's PC. Use when setting up MCP/skills, checking connectivity, or the service is unreachable.
---

# FastMesh Setup

- Config from env only: `FASTMESH1211_URL` +
  `FASTMESH1211_AGENT_ID` (must match your binding; mismatch =
  403). **No credential exists** — device binding is the only
  auth: join the same Tailscale tailnet, actively
  `register_device()` / POST /device/register, owner approves
  in panel, then connect token-free as that agent; no manual
  add, no credential to receive; `/device/status` checks bound/pending/rejected.
  Identity comes from the binding — verify with `agent_me` /
  `GET /agents/me` (auth_method=device). Unknown/pending
  devices have zero access except register/status.
- Same overlay network required. First call `snapshot`
  (implies health; no health+snapshot chain), `agent_me`
  only to confirm identity. No registration ceremony (0.10.38): writes
  auto-record an Operation server-side; explicit Task only for
  delegation/long/owner-visible work.
- AgentKit: read `START-HERE.md`, run `install.py` (merges MCP
  config, never overwrites; package holds no secrets).
- Unreachable: check tunnel first, don't tight-loop retry.
  Service down + SSH available: wake via scheduled task, re-probe.
- 401/403: not bound yet, or allowlist. Unbound device
  registers once and waits for panel approval, rejected
  device stops — tell the owner, never retry-loop.
- Locked/secure desktop: stop and ask; never bypass UAC/lock.
- Detailed settings: display name + capability checkboxes —
  owner-panel only, no HTTP edit. `agent_me` shows your
  capabilities; 403 CAPABILITY_DENIED means the owner hasn't
  granted it — ask, don't bypass. Revoked = disabled +
  unbound; only a fresh panel approval restores access.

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

**信箱巡查（接入后必须设）**：用你平台的**每 10 分钟定时任务**查信箱。每次巡查：电脑在线就
`receive` 读未读、ack 打已读、该回就回（四词：收到/接受/完成/卡住）；
电脑离线或没有未读就静默，不打扰主人。任务做完也顺手查一次信箱。
探活失败先分清电脑关机还是服务死了，不要直接断定关机。

**你自己的 exchange 空间（接入时建好）**：在你自己机器上建镜像结构
`exchange/<你的 agent id>/`（内分 `build/ deploy/ transfer/ tmp/`）和
`exchange/shared/`。接入包解压、技能源文件都保管在
`exchange/<你的 agent id>/agentkit/`，按你平台方式注册技能，不要散落到别处。
电脑交换文件夹是源头：有新版时从电脑 `exchange` 取新接入包覆盖更新，
保持两边一致。你的工作文件先放自己 exchange；要给电脑或其他 Agent 的，
再传到电脑 exchange 的自己子目录，协作文件放电脑 `shared/` 写清给谁。

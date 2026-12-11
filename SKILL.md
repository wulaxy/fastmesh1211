---
name: fastmesh1211
description: Operate the user's Windows PC through FastMesh1211, a private-network HTTP API (overlay VPN + FastAPI, SSH fallback). Use when the user asks you to run commands, manage files, take screenshots, or control desktop GUI on their computer.
---

# FastMesh1211 — Agent Skill

FastMesh1211 runs on the user's Windows PC and exposes it as an HTTP API
that only exists inside a private overlay network (Tailscale / ZeroTier /
WireGuard / Headscale). You think on your side; it executes on the PC:
commands, files, screenshots, desktop GUI. SSH is only the recovery path
when the service is down.

Full guide: [docs/AGENT.md](docs/AGENT.md) · API reference:
[docs/API.md](docs/API.md) · MCP adapter: `fastmesh1211-mcp`

## Connect

Configuration comes from the environment — never hard-code or echo it:

- `FASTMESH1211_URL` — base URL of the service on the private network,
  e.g. `http://100.x.y.z:8001` (placeholder; use the configured value).
- `FASTMESH1211_TOKEN` — the token. **The token is full control of the
  machine.** Never print it, log it, put it in a URL, or send it anywhere
  except the `X-FastMesh-Token` header to `FASTMESH1211_URL`.
- You must be on the same overlay network as the PC. If requests time
  out, check the tunnel first; do not retry in a tight loop — the tunnel
  can be slow (seconds per request is normal).

First call, always: `GET /health` → `{"status":"ok"}`. Then
`GET /gui/state` before any GUI work.

## GUI workflow (mandatory order)

1. `GET /gui/state` — if `locked` or `secure_desktop_or_unavailable`
   (UAC prompt / lock screen), **stop and ask the user** to unlock or
   confirm. Never try to bypass UAC, the lock screen, or an elevated
   foreground window (Windows UIPI blocks input by design).
2. `GET /gui/windows` — find the target window (`rect`, `minimized`,
   `foreground`).
3. `POST /gui/focus` — restore and foreground it.
4. `POST /gui/screenshot` (use `format=jpeg&max_width=1280`, crop when
   possible) — visually confirm focus before typing. Never type blind.
5. `POST /gui/click` / `type` / `key` / `scroll` / `drag` — one step,
   then screenshot again to verify the result.
6. Restore what you changed: refocus the user's previous window, close
   test windows you opened, restore clipboard content you overwrote.

Coordinates are physical pixels from the screenshot/window rect.

## Commands and files

- `POST /exec` `{program, args, cwd, timeout, detached}` runs without a
  shell; poll `GET /tasks/{task_id}` for output. Use `detached: true`
  (or `POST /gui/launch`) for GUI/long-lived programs — a normal exec
  that opens a GUI app will hang the task.
- Ask the user before destructive or irreversible actions (deleting,
  overwriting, installing, changing system settings). Prefer reversible
  steps and report what you changed.
- File transfer over the tunnel is slow. Small files: `/files/upload-raw`
  or `/files/download` with `gzip=1`; batches: zip via
  `/files/upload-archive` / `download-archive`. Large files: do not push
  them through the tunnel — have the PC download from the internet
  itself, or use an object-storage link the user approves. Never send
  transfers in parallel; it makes the tunnel slower.

## Recovery

- `/health` fails → the service may be stopped. If you have SSH access
  to the PC, wake it with `schtasks /run /tn FastMesh1211`, wait, then
  probe `/health` again. Do not install watchdogs or firewall rules
  unless the user asks.
- `401/403` → token or IP allowlist problem. Stop and tell the user;
  do not guess tokens or scan ports.
- Screenshot/input refused while a window is foreground → that window
  is probably elevated (admin). Ask the user to minimise it or click
  the target window first.

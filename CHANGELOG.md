# Changelog

## 0.7.0 - 2026-12-11

- Renamed from muse-agent to **FastMesh1211** (FastMesh + naming date,
  to stand apart from same-named projects): package `fastmesh1211`,
  commands `fastmesh1211` / `fastmesh1211-client`, exe
  `fastmesh1211.exe`, scheduled task `FastMesh1211`, environment
  prefix `FASTMESH1211_*`, token header `X-FastMesh-Token`.
- Compatibility kept: legacy `MUSE_AGENT_*` environment variables,
  legacy `X-Muse-Token` header, and the pre-rename data directory are
  honoured as fallbacks.
- Positioning: a private-network API endpoint for any personal agent
  (overlay VPN intranet + FastAPI bound to the private address only,
  token + IP allowlist, SSH as the recovery path).
- Added blue/white mesh-F icon (`assets/icon.svg|png|ico`), embedded
  in the PyInstaller exe and the Inno Setup installer.
- Inno Setup installer script verified compiling with Inno Setup
  6.7.3 (`ISCC.exe installer\fastmesh1211.iss`). Binaries remain
  unsigned; verify SHA256 before running.

## 0.6.0 - 2026-12-11

- Split the single-file service into a `src/muse_agent` package
  (config, security, tasks, files, system, screenshot, GUI, client, CLI).
- Externalised configuration: config file + `MUSE_AGENT_*` environment
  overrides; safe loopback default; first run generates and stores a token.
- Added Python client library and `muse-agent-client` command-line tool.
- Added unit tests, offline OpenAPI document, API documentation,
  PyInstaller spec and Inno Setup installer script.
- Behaviour and security model unchanged from 0.5.0.

## 0.5.0 - 2026-12-11

- GUI phase 4: desktop state (lock/UAC detection), window rect/focus,
  scroll, drag, clipboard, launch-and-wait, screenshot crop/monitor.

## 0.4.0 - 2026-12-11

- Transfer optimisation: gzip, raw upload, zip batch transfer.

## 0.3.0 - 2026-12-11

- Hardening: docs endpoints off, audit log with redaction, IP allowlist,
  task persistence, detached exec with process-tree kill, single instance.

## 0.2.0 - 2026-12-11

- System info, screenshot, GUI move/click/type/key/windows.

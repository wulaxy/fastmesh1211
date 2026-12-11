# Changelog

## 0.8.0 - 2026-12-11

- GUI element location via Windows UI Automation (`uiautomation`
  package): `GET /gui/elements` enumerates a window's element tree
  (name/control_type/automation_id/rect/enabled, depth and count
  capped), `POST /gui/element/click` and `/gui/element/focus` act by
  name/automation_id/control_type (Invoke pattern first, coordinate
  fallback; 404 absent, 409 with candidates when ambiguous, 403 for
  elevated windows). Prefer elements over screenshot coordinates.
- Streaming command output: `POST /exec/stream` returns NDJSON events
  (start/stdout/stderr/heartbeat/exit) as lines are printed; the task
  is persisted like a normal `/exec`, timeout and client disconnect
  kill the process tree. Client `exec_stream`, CLI `exec --stream`,
  MCP `exec_stream` (collected transcript).
- Resumable file transfer: chunked upload sessions
  (`/files/upload-session/*`, keyed by path+size+sha256 so re-init
  resumes, per-chunk and whole-file SHA256 verification, 7-day
  expiry), `Range` support on `/files/download` (206), and
  `GET /files/stat`. Client/CLI `upload`/`download` resume
  automatically.

## 0.7.1 - 2026-12-11

- Agent integration layer: `SKILL.md` (agent-readable skill),
  `docs/AGENT.md` (onboarding guide: overlay join, env config, GUI
  workflow, UAC/lock stop rules, file-transfer strategy, recovery).
- MCP adapter `fastmesh1211-mcp` (stdio, optional dependency
  `pip install ".[mcp]"`): health/state/windows/screenshot/input/
  clipboard/launch/exec/files as MCP tools. Main service unaffected
  when MCP is not installed.
- `examples/`: Python client, curl, OpenAI-style tool JSON, MCP client
  config, `.env.example` (placeholders only).
- Python client gained file list/download/upload-raw helpers.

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

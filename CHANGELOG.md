# Changelog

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

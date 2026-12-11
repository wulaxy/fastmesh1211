# muse-agent

Authenticated remote execution and GUI control service for Windows.
An agent (or script) on another machine can run commands, transfer files,
take screenshots and operate the desktop through a small HTTP API —
without giving it an interactive remote-desktop session.

> Name note: `muse-agent` is a working title. Rename before any public
> release to avoid trademark collisions.

## Security model — read this first

- **The token is full control of the machine.** Anyone with the token can
  run arbitrary commands as the logged-on user. Treat it like a password.
- Default bind is `127.0.0.1` only. To reach it from another machine,
  bind a private-network address explicitly (for example a Tailscale
  address) and set `allowed_ips`. Never bind `0.0.0.0` on an untrusted
  network; there is no TLS in the service itself.
- Every route except `GET /health` requires `X-Muse-Token`.
  `/docs`, `/redoc`, `/openapi.json` are disabled at runtime.
- The service runs with **normal privileges** in the user's logon
  session. It cannot interact with UAC secure-desktop prompts, the lock
  screen, or elevated foreground windows (Windows UIPI). That is by
  design: a human confirms admin prompts. Do not run it elevated.
- Audit log records source IP, method, path, status and duration, with
  secret-looking parameters redacted. Clipboard content is never logged.

## Install

### Windows installer / portable exe

Build or download `muse-agent.exe`, put it in a folder, run it once.
First run creates `config.json`-adjacent data (`logs/`, `tasks/`,
`token.txt`) — see Configuration. `installer/install-task.ps1`
registers a logon scheduled task; `installer/muse-agent.iss` builds a
per-user Inno Setup installer (no admin required).

### From source

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py
```

Or `pip install .` and run `muse-agent`.

## Configuration

Config file search order: `$MUSE_AGENT_CONFIG`, `./config.json`,
next to the exe, then `%LOCALAPPDATA%\muse-agent\config.json`.
Environment variables (`MUSE_AGENT_HOST`, `_PORT`, `_TOKEN`,
`_ALLOWED_IPS` comma-separated, `_DATA_DIR`, `_LOG_DIR`, `_TASKS_DIR`,
`_TOKEN_FILE`) override the file. See `config.example.json`.

```json
{
  "host": "127.0.0.1",
  "port": 8001,
  "token": "",
  "allowed_ips": ["127.0.0.1"]
}
```

Empty `token` on first run generates one and stores it in
`token.txt` under the data directory. Legacy configs with only
`host`/`port`/`token`/`allowed_ips` keep working unchanged.

## Use

```bash
muse-agent-client health
muse-agent-client state
muse-agent-client windows
muse-agent-client focus --process notepad.exe
muse-agent-client screenshot shot.jpg --max-width 1280
```

Python client and full route list: [docs/API.md](docs/API.md).
Offline OpenAPI schema: [docs/openapi.json](docs/openapi.json).

GUI guidance: check `state` first, confirm the target window with
`windows`/`focus`, screenshot to confirm focus, then type. If state is
`locked` or `secure_desktop_or_unavailable`, stop and let the user
unlock / confirm the UAC prompt.

## Recovery

No watchdog by design. If the service is stopped, start the scheduled
task again (`schtasks /run /tn muse-agent`) or relaunch the exe, then
probe `GET /health`. Logs are in `<data_dir>/logs/agent.log`.
To stop it, end the task and kill the listening process tree
(`netstat -ano | findstr :8001`, then `taskkill /PID <pid> /F /T`).

## Development

```bash
pip install -e ".[dev]"
pytest            # unit tests (tests/unit)
python scripts/generate_openapi.py
pyinstaller installer/muse-agent.spec --noconfirm   # Windows only
```

Real-desktop integration scripts live in `tests/integration/` and are
not run by default. Personal deployment helpers belong in `local/`
(git-ignored) and are not part of the distributable.

## License

MIT. See [LICENSE](LICENSE).

# FastMesh1211

![FastMesh1211 icon](assets/icon.png)

**给个人 Agent 的私有内网接口。**

FastMesh1211 把一台 Windows 电脑变成个人 Agent 可调用的 HTTP API：
Agent 在云端或另一台机器上思考，FastMesh1211 在本地执行——跑命令、
传文件、截图、操作桌面 GUI。

方案三层，缺一不可：

1. **Overlay VPN 组内网**：Tailscale、ZeroTier、WireGuard、Headscale
   等任意一种，把 Agent 所在机器和这台电脑放进同一张私有虚拟内网。
2. **FastAPI 只绑内网**：服务只监听内网地址（或回环），公网不开任何
   端口；再加 Token 鉴权和来源 IP 白名单。
3. **SSH 兜底**：服务停了，用 SSH 登录把计划任务重新唤醒。

不绑任何 Agent 平台：只要能发 HTTP 请求、进得了你的私有内网，
任何个人 Agent（云端助理、自托管 Agent、脚本）都能接入。

> 1211 是定名日期后缀，用于和同名项目区分。本项目原名 muse-agent，
> 0.7.0 起改名；旧环境变量 `MUSE_AGENT_*` 和旧请求头 `X-Muse-Token`
> 仍兼容，新代码请用 `FASTMESH1211_*` 和 `X-FastMesh-Token`。

## Security model — read this first

- **The token is full control of the machine.** Anyone with the token can
  run arbitrary commands as the logged-on user. Treat it like a password.
- Default bind is `127.0.0.1` only. To reach it from another machine,
  bind a private-network address explicitly (for example a Tailscale
  address) and set `allowed_ips`. Never bind `0.0.0.0` on an untrusted
  network; there is no TLS in the service itself — the overlay VPN
  provides the encrypted transport.
- Every route except `GET /health` requires `X-FastMesh-Token`
  (legacy `X-Muse-Token` also accepted). `/docs`, `/redoc`,
  `/openapi.json` are disabled at runtime.
- The service runs with **normal privileges** in the user's logon
  session. It cannot interact with UAC secure-desktop prompts, the lock
  screen, or elevated foreground windows (Windows UIPI). That is by
  design: a human confirms admin prompts. Do not run it elevated.
- Audit log records source IP, method, path, status and duration, with
  secret-looking parameters redacted. Clipboard content is never logged.

## Install

### Windows installer / portable exe

FastMesh1211 is a normal desktop app: double-click `fastmesh1211.exe`
(or the desktop / Start-menu shortcut from the installer) and the
main window opens — service status, start/stop/restart, autostart
toggle, token (masked, copy, regenerate), allowed-IP list and live
logs. Closing the window minimises to the system tray and the
background service keeps running; right-click the tray icon for
打开主窗口 / 启动·停止服务 / 退出. Only 退出 (with confirmation)
stops the service. The GUI and the service are separate processes,
so the window can close or crash without taking the API down.

Run modes:

```powershell
fastmesh1211.exe            # main window (starts the service)
fastmesh1211.exe --tray     # tray only + service (logon autostart)
fastmesh1211.exe --service  # headless HTTP service only
```

First run creates `config.json`-adjacent data (`logs/`, `tasks/`,
`token.txt`) — see Configuration. The installer optionally registers
a logon scheduled task named `FastMesh1211` (tray mode); the same
toggle lives in the main window. Uninstalling stops the service,
removes the task and shortcuts, and asks whether to keep config /
token / logs.

To build the per-user Windows installer (no admin required), install
[Inno Setup 6](https://jrsoftware.org/isinfo.php), build the exe with
PyInstaller first (see Development), then compile:

```powershell
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" installer\fastmesh1211.iss
# -> dist\fastmesh1211-0.9.1-setup.exe
```

Binaries are **not code-signed**, so Windows SmartScreen will warn on
first run ("More info" → "Run anyway"). Verify downloads against the
SHA256 published with them before running:

```powershell
Get-FileHash .\fastmesh1211-0.9.1-setup.exe -Algorithm SHA256
```

### From source

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python app.py          # main window
.venv\Scripts\python app.py --tray   # tray + service
```

Or `pip install .` and run `fastmesh1211`.

## Configuration

Config file search order: `$FASTMESH1211_CONFIG`, `./config.json`,
next to the exe, then `%LOCALAPPDATA%\FastMesh1211\config.json`
(pre-rename `%LOCALAPPDATA%\muse-agent\config.json` is read as a
migration fallback). Environment variables (`FASTMESH1211_HOST`,
`_PORT`, `_TOKEN`, `_ALLOWED_IPS` comma-separated, `_DATA_DIR`,
`_LOG_DIR`, `_TASKS_DIR`, `_TOKEN_FILE`) override the file; the legacy
`MUSE_AGENT_*` prefix is honoured when the new one is unset.
See `config.example.json`.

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

For the overlay setup, set `host` to the machine's private-network
address (for example its Tailscale `100.x` address) and `allowed_ips`
to the agent machine's private address plus `127.0.0.1`.

## Use

```bash
fastmesh1211-client health
fastmesh1211-client state
fastmesh1211-client windows
fastmesh1211-client focus --process notepad.exe
fastmesh1211-client screenshot shot.jpg --max-width 1280
fastmesh1211-client elements --process notepad.exe
fastmesh1211-client element-click --title Calculator --name 7
fastmesh1211-client exec --stream python build.py
fastmesh1211-client upload big.zip 'D:\tmp\big.zip'    # resumable
fastmesh1211-client download 'D:\tmp\big.zip' big.zip   # resumable
```

Python client and full route list: [docs/API.md](docs/API.md).
Offline OpenAPI schema: [docs/openapi.json](docs/openapi.json).
Project structure for maintainers: [docs/STRUCTURE.md](docs/STRUCTURE.md).

## Agent 接入

电脑端装好服务后，Agent 侧接入见 [docs/AGENT.md](docs/AGENT.md)，
技能版说明在 [SKILL.md](SKILL.md)（可直接给 Agent 读）。三种接法：

- **Python 客户端 / CLI**：配置 `FASTMESH1211_URL` 与
  `FASTMESH1211_TOKEN` 环境变量（模板 `examples/.env.example`）。
- **MCP**：`pip install ".[mcp]"` 后启动 `fastmesh1211-mcp`（stdio），
  把接口包成 MCP 工具；客户端配置示例 `examples/mcp.json`。
- **裸 HTTP / 工具调用**：示例在 `examples/`（curl、Python、
  OpenAI 风格工具 JSON）。

GUI guidance: check `state` first, confirm the target window with
`windows`/`focus`, screenshot to confirm focus, then type. If state is
`locked` or `secure_desktop_or_unavailable`, stop and let the user
unlock / confirm the UAC prompt.

## Recovery

No watchdog by design. If the service is stopped, SSH in and start the
scheduled task again (`schtasks /run /tn FastMesh1211`, tray mode —
it also revives a dead service without popping the window) or
relaunch the exe, then probe `GET /health`. On the desktop, the
tray icon and main window show the same status. Logs are in `<data_dir>/logs/agent.log`.
To stop it, end the task and kill the listening process tree
(`netstat -ano | findstr :8001`, then `taskkill /PID <pid> /F /T`).

## Development

```bash
pip install -e ".[dev]"
pytest            # unit tests (tests/unit)
ruff check src/ tests/   # lint
python scripts/generate_openapi.py
pyinstaller installer/fastmesh1211.spec --noconfirm   # Windows only
```

Icon source and renders live in `assets/` (`icon.svg`, `icon.png`,
multi-size `icon.ico` embedded in the exe and the installer).

Real-desktop integration scripts live in `tests/integration/` and are
not run by default. Personal deployment helpers belong in `local/`
(git-ignored) and are not part of the distributable.

## License

MIT. See [LICENSE](LICENSE).

## Code signing policy

Free code signing provided by [SignPath.io](https://signpath.io),
certificate by [SignPath Foundation](https://signpath.org).

- **Authors / reviewers:** [@wulaxy](https://github.com/wulaxy) is the
  sole author and reviewer of this project.
- **Approvers:** release builds are approved manually by @wulaxy
  before signing.
- **Privacy:** this program does not transfer any information to
  other networked systems unless specifically requested by the user
  or the person installing or operating it. It binds only to the
  address configured by the user (loopback by default) and serves
  only clients presenting the user's token from allowlisted IPs.

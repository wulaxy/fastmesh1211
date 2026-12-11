# FastMesh1211 API

Base URL is wherever the service is bound (default `http://127.0.0.1:8001`).
Every route except `GET /health` requires header `X-FastMesh-Token: <token>`
(legacy `X-Muse-Token` also accepted).
If `allowed_ips` is configured, other source IPs get `403`.
Runtime `/docs`, `/redoc` and `/openapi.json` are disabled; the offline
schema is in `openapi.json` next to this file.

## Health and system

- `GET /health` → `{"status":"ok"}` (unauthenticated, no version disclosure)
- `GET /system` → CPU, memory, disks, top processes

## Command execution

- `POST /exec` `{program, args[], cwd, timeout, detached}` → `{task_id, status}`
  Runs without a shell. Detached mode is for long-lived/GUI programs.
- `GET /tasks/{task_id}` → status, return code, stdout/stderr (truncated
  in the response), pid, timestamps. Tasks persist across restarts.

## Files

- `POST /files/upload?path=...&gzip=0|1` (multipart `file`)
- `POST /files/upload-raw?path=...&gzip=0|1` (raw body; `Content-Encoding: gzip` also works)
- `POST /files/upload-archive?path=...` (raw zip body, zip-slip safe)
- `GET /files/download?path=...&gzip=0|1`
- `GET /files/download-archive?path=...` (directory as zip)
- `GET /files/list?path=...`

## Screenshot

- `POST /screenshot?format=png|jpeg&quality=&max_width=&monitor=&x=&y=&width=&height=`
  `monitor=0` is all monitors combined, `1` is primary (default).
  Crop parameters must be supplied together.

## GUI

- `GET /gui/state` → `normal` / `locked` / `secure_desktop_or_unavailable` /
  `unknown`, foreground window, screen and monitors. On a UAC secure
  desktop or lock screen, screenshot/input are refused by Windows; wait
  for the user, never try to bypass.
- `GET /gui/windows` → visible windows with `rect`, `minimized`, `foreground`
- `POST /gui/focus` `{hwnd}` or `{title_contains}` or `{process}`
- `GET /gui/screen`
- `POST /gui/move` `{x,y}` · `POST /gui/click` `{x,y,button,clicks}`
- `POST /gui/scroll` `{x,y,amount,horizontal}` · `POST /gui/drag` `{x1,y1,x2,y2,duration,button}`
- `POST /gui/type` `{text}` · `POST /gui/key` `{key}` or `{keys:[...]}`
- `GET /gui/clipboard` · `POST /gui/clipboard` `{text}` (logs length only)
- `POST /gui/launch` `{program,args,wait_title_contains,timeout}`

Coordinates are physical pixels. An elevated foreground window blocks
input and focus switching from this normal-integrity service (UIPI);
minimise it or ask the user to click the target window first.

## Python client and CLI

```python
from fastmesh1211.client import FastMesh1211Client
client = FastMesh1211Client("http://127.0.0.1:8001", token="...")
print(client.state())
print(client.windows())
client.click(960, 540)
```

```bash
fastmesh1211-client --url http://127.0.0.1:8001 health
fastmesh1211-client windows
fastmesh1211-client focus --process notepad.exe
fastmesh1211-client screenshot shot.jpg --max-width 1280
fastmesh1211-client launch notepad.exe --wait-title Notepad
```

Token resolution for the client: `--token` > `FASTMESH1211_TOKEN` >
`FASTMESH1211_TOKEN_FILE` > `~/.config/fastmesh1211/token.txt` > `./token.txt`
(legacy `MUSE_AGENT_*` variables and token path honoured as fallbacks).

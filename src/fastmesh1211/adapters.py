"""Hook adapters for local software (the plugin layer).

Each adapter is declarative: how to detect the software, how to
install/uninstall our hook entries in its own config, and how its
events map onto the bus. Adapters are built in and reviewed with the
codebase -- there is deliberately no arbitrary plugin code loading,
because FastMesh holds full control of the machine.

Installing an adapter only ever merges our own marked entries into
the target config (backing it up first) and uninstalling removes
exactly those entries, so hooks the user wrote themselves survive
both operations untouched. Where a config slot is single-value
(Codex ``notify`` — Codex desktop itself occupies it for
computer-use), a foreign argv value is chained: our forwarder
runs the original program with the same arguments first, then
emits the event; uninstall restores the original value. Only a
non-argv value is a conflict.

Adapters:
- Trae CN: ~/.trae-cn/hooks.json, Stop + Notification, stdin JSON.
- Claude Code: ~/.claude/settings.json hooks, Stop + Notification,
  stdin JSON (exec-form command so no shell quoting is involved).
- Codex: ~/.codex/config.toml top-level ``notify`` program; Codex
  appends one JSON argument (type agent-turn-complete).
- Cursor: ~/.cursor/hooks.json (version 1), stop, stdin JSON with
  status completed/aborted/error kept in the payload.
- WorkBuddy: ~/.workbuddy/settings.json hooks, Claude-Code-shaped
  Stop + Notification, stdin JSON. Config is cached at startup, so
  the app must be fully quit and reopened after toggling.
- MiniMax Code: a local plugin package under ~/.minimax/plugins/
  (manifest + hooks/hooks.json), Stop + PermissionRequest.
- OpenCode: a global plugin file ~/.config/opencode/plugins/,
  session.idle / session.error events.
- 豆包 (Doubao): no local hook mechanism (plugin hooks need an
  in-app personal plugin install and are not guaranteed to run),
  so the adapter is detected-but-unsupported and says so.
"""
from __future__ import annotations

import json
import re
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

# No FastAPI import at module level: the desktop panel imports this
# module (list_adapters/set_adapter) in the GUI process, and dragging
# the FastAPI stack in made the first click on the 监听 page stall
# for ~0.4s.  The router is built by make_router() in the service.
from .core import logger, settings
from .events import inbox_dir

# Marker embedded in every hook command we install, so install /
# uninstall can find exactly our entries and nothing else.
MARKER = "fastmesh1211-hook"


@dataclass(frozen=True)
class AdapterSpec:
    id: str
    name: str
    description: str
    source: str            # event "source" value on the bus
    event_types: tuple[str, ...]
    note: str = ""         # one-line hint shown in the panel
    supported: bool = True  # False: detected but no hook mechanism


# ---------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------

def _home(home: Path | None = None) -> Path:
    return Path(home) if home else Path.home()


def _hook_script_path(adapter_id: str) -> Path:
    return settings.data_dir / "hooks" / f"{adapter_id}-{MARKER}.ps1"


def _ingest_url() -> str:
    host = settings.host
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{settings.port}/events/ingest"


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _render_hook_script(app_name: str, source: str, default_type: str,
                        input_mode: str = "stdin",
                        chain_argv: list | None = None) -> str:
    """Tiny forwarder: hook JSON -> POST /events/ingest, with a
    file-drop fallback if HTTP is unreachable. Silent, exit 0, no
    stdout: it must never disturb the host app (a Stop hook that
    prints or exits non-zero can change the agent's behaviour).

    input_mode "stdin": JSON on stdin, event type from -EventType.
    input_mode "arg": JSON as the last command-line argument (Codex
    notify), event type fixed.
    """
    inbox_dir_ps = _ps_quote(str(inbox_dir()))
    debug_log = _ps_quote(str(settings.log_dir / "hook-debug.log"))
    if input_mode == "arg":
        head = f'$EventType = "{default_type}"\n'
        read = ('$raw = ""\n'
                '    if ($args.Count -gt 0) {'
                ' $raw = [string]$args[$args.Count - 1] }')
    else:
        head = f'param([string]$EventType = "{default_type}")\n'
        read = "$raw = [Console]::In.ReadToEnd()"
    chain = ""
    if chain_argv:
        # Single-value slot (Codex notify) already owned by the
        # app itself: run the original program with the exact
        # same arguments first, then forward our event. Neither
        # side loses its notification.
        argv = " ".join(_ps_quote(a) for a in chain_argv)
        chain = (f"try {{ & {argv} @args | Out-Null }} "
                 f"catch {{}}\n")
    return f"""# FastMesh event forwarder for {app_name} hooks. Do not edit;
# regenerated by the FastMesh panel (监听 page).
{head}$ErrorActionPreference = "SilentlyContinue"
$DebugLog = {debug_log}
$InboxDir = {inbox_dir_ps}
function Write-HookDebug($entry) {{
    try {{
        $dir = Split-Path -Parent $DebugLog
        if ($dir -and -not (Test-Path -LiteralPath $dir)) {{
            [System.IO.Directory]::CreateDirectory($dir) | Out-Null
        }}
        $entry.ts = (Get-Date).ToString("o")
        $line = $entry | ConvertTo-Json -Depth 6 -Compress
        [System.IO.File]::AppendAllText($DebugLog,
            $line + [Environment]::NewLine, [System.Text.Encoding]::UTF8)
    }} catch {{}}
}}
{chain}try {{
    {read}
    $rawLen = 0
    if ($null -ne $raw) {{ $rawLen = $raw.Length }}
    $parsed = $false
    $parseError = ""
    $payload = [pscustomobject]@{{}}
    if ($rawLen -gt 0) {{
        try {{
            $obj = $raw | ConvertFrom-Json
            $parsed = $true
            if ($null -ne $obj) {{ $payload = $obj }}
        }} catch {{ $parseError = $_.Exception.Message }}
    }}
    $payloadEmpty = (-not $parsed) -or `
        ($payload -isnot [pscustomobject]) -or `
        ($payload.PSObject.Properties.Count -eq 0)
    if ($payload -isnot [pscustomobject]) {{
        $payload = [pscustomobject]@{{ value = $payload }}
    }}
    $session = $null
    foreach ($k in @("session_id", "sessionId", "conversation_id",
                      "thread-id")) {{
        if ($payload.PSObject.Properties[$k] -and $payload.$k) {{
            $session = [string]$payload.$k; break }}
    }}
    $cwd = $null
    foreach ($k in @("cwd", "workspace_roots", "workspace",
                      "workspace_root", "project_path")) {{
        if ($payload.PSObject.Properties[$k] -and $payload.$k) {{
            $v = $payload.$k
            if ($v -is [System.Array]) {{
                if ($v.Count -gt 0) {{ $cwd = [string]$v[0] }}
            }} else {{ $cwd = [string]$v }}
            if ($cwd) {{ break }}
        }}
    }}
    $body = @{{
        source = "{source}"
        type = $EventType
        session_id = $session
        cwd = $cwd
        payload = $payload
        payload_empty = $payloadEmpty
    }} | ConvertTo-Json -Depth 12 -Compress
    $httpOk = $false
    $httpError = ""
    $inboxOk = $false
    try {{
        Invoke-RestMethod -Method Post -Uri "{_ingest_url()}" `
            -ContentType "application/json; charset=utf-8" `
            -Body ([System.Text.Encoding]::UTF8.GetBytes($body)) `
            -TimeoutSec 5 | Out-Null
        $httpOk = $true
    }} catch {{
        $httpError = $_.Exception.Message
        # HTTP unreachable (e.g. hook sandbox): file-drop fallback,
        # the event bus drains this on the next query.
        try {{
            [System.IO.Directory]::CreateDirectory($InboxDir) | Out-Null
            $inbox = Join-Path $InboxDir `
                ("{{0}}-{{1}}.jsonl" -f $PID,
                 [guid]::NewGuid().ToString("N").Substring(0, 12))
            [System.IO.File]::AppendAllText($inbox, $body + "`n",
                [System.Text.Encoding]::UTF8)
            $inboxOk = $true
        }} catch {{}}
    }}
    Write-HookDebug @{{
        source = "{source}"; type = $EventType; raw_len = $rawLen
        parsed = $parsed; parse_error = $parseError
        payload_empty = $payloadEmpty; session_id = $session; cwd = $cwd
        http_ok = $httpOk; http_error = $httpError
        inbox_fallback = $inboxOk
    }}
}} catch {{
    Write-HookDebug @{{
        source = "{source}"; type = $EventType; exception = $_.Exception.Message
    }}
}}
exit 0
"""


def _write_hook_script(adapter_id: str, app_name: str, source: str,
                       default_type: str,
                       input_mode: str = "stdin",
                       chain_argv: list | None = None) -> Path:
    script = _hook_script_path(adapter_id)
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        _render_hook_script(app_name, source, default_type,
                            input_mode, chain_argv=chain_argv),
        encoding="utf-8")
    return script


def _ps_command(script: Path, bus_type: str) -> str:
    return (f'powershell -NoProfile -ExecutionPolicy Bypass '
            f'-File "{script}" -EventType {bus_type}')


def _is_ours(hook: object) -> bool:
    if not isinstance(hook, dict):
        return False
    if MARKER in str(hook.get("command") or ""):
        return True
    args = hook.get("args")
    return isinstance(args, list) and any(
        MARKER in str(a) for a in args)


def _load_json_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError(
            f"{path} 不是有效的 JSON，未做任何修改") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path} 内容不是 JSON 对象，未做任何修改")
    return data


def _backup(path: Path) -> Path | None:
    if not path.is_file():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.bak-fastmesh-{stamp}")
    backup.write_bytes(path.read_bytes())
    return backup


def _strip_ours(data: dict) -> dict:
    """Remove our entries from a hooks mapping, both shapes:
    matcher groups (Trae/Claude: {matcher, hooks: [...]}) and flat
    entries (Cursor: {command, ...})."""
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return data
    for event_name in list(hooks):
        entries = hooks[event_name]
        if not isinstance(entries, list):
            continue
        kept = []
        for entry in entries:
            if _is_ours(entry):
                continue  # flat entry of ours (Cursor)
            if isinstance(entry, dict) and isinstance(
                    entry.get("hooks"), list):
                inner = [h for h in entry["hooks"] if not _is_ours(h)]
                if not inner:
                    continue  # group was entirely ours
                entry = {**entry, "hooks": inner}
            kept.append(entry)
        if kept:
            hooks[event_name] = kept
        else:
            del hooks[event_name]
    return data


def _hooks_contain_ours(data: dict) -> bool:
    hooks = data.get("hooks") or {}
    if not isinstance(hooks, dict):
        return False
    for entries in hooks.values():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if _is_ours(entry):
                return True
            if isinstance(entry, dict):
                if any(_is_ours(h) for h in (entry.get("hooks") or [])):
                    return True
    return False


def _state_path() -> Path:
    return settings.data_dir / "adapters.json"


def _read_state() -> dict:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                    encoding="utf-8")


def _record_state(adapter_id: str, **fields) -> None:
    state = _read_state()
    state[adapter_id] = {**fields, "at": int(time.time())}
    _write_state(state)


def _json_hooks_install(adapter_id: str, path: Path, entries: dict,
                        *, version_key: bool) -> dict:
    """Merge our hook entries into a JSON config file.

    entries: event name -> list entry to append. Only our marked
    entries are touched; the original file is backed up first."""
    existed = path.is_file()
    data = _load_json_file(path)
    backup = _backup(path)
    added_hooks_key = "hooks" not in data
    data = _strip_ours(data)
    if version_key:
        data.setdefault("version", 1)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"{path} 的 hooks 字段不是对象，未做任何修改")
    for event_name, entry in entries.items():
        groups = hooks.get(event_name)
        hooks[event_name] = (groups if isinstance(groups, list)
                             else []) + [entry]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    _record_state(adapter_id, installed=True,
                  created_file=not existed,
                  added_hooks_key=added_hooks_key)
    logger.info("adapter %s installed hooks=%s backup=%s",
                adapter_id, path, backup)
    return {"ok": True, "hooks_path": str(path),
            "backup": str(backup) if backup else None}


def _json_hooks_uninstall(adapter_id: str, path: Path) -> dict:
    if not path.is_file():
        return {"ok": True, "removed": False}
    data = _load_json_file(path)
    backup = _backup(path)
    data = _strip_ours(data)
    state = (_read_state().get(adapter_id) or {})
    created = bool(state.get("created_file")
                   or state.get("created_hooks_file"))
    hooks = data.get("hooks") or {}
    if created and not hooks and set(data) <= {"version", "hooks"}:
        # We created this file and nothing of the user's is in it.
        path.unlink()
    else:
        if not hooks and state.get("added_hooks_key"):
            data.pop("hooks", None)
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
    _record_state(adapter_id, installed=False)
    logger.info("adapter %s uninstalled hooks=%s backup=%s",
                adapter_id, path, backup)
    return {"ok": True, "removed": True,
            "backup": str(backup) if backup else None}


def _json_hooks_installed(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        return _hooks_contain_ours(_load_json_file(path))
    except ValueError:
        return False


# ---------------------------------------------------------------------
# Trae CN
# ---------------------------------------------------------------------
# Trae's official hook mechanism: ~/.trae-cn/hooks.json, six events,
# JSON on stdin, PowerShell on Windows. We subscribe to Stop (agent
# finished output, about to end the turn) and Notification (waiting
# for user confirmation, or task completed; asynchronous, never
# blocks the agent).
# Caveat (verified on a real install): writing hooks.json is not
# enough. Trae ignores it until the user enables “已配置的 Hooks”
# in Trae 设置 > Hooks (security prompt) and picks 本地自动运行
# instead of sandbox mode, which can block delivery. The panel
# 监听 page and docs say this; sessions started before enabling
# never fire the hooks.

TRAE_CN = AdapterSpec(
    id="trae-cn",
    name="Trae CN",
    description="任务完成、等待确认时通知 Agent",
    source="trae-cn",
    event_types=("trae.task_stop", "trae.notification"),
    note="还需在 Trae 设置 > Hooks 启用「已配置的 Hooks」并选本地自动运行",
)

_TRAE_HOOK_EVENTS = {
    "Stop": "trae.task_stop",
    "Notification": "trae.notification",
}


def trae_detect(home: Path | None = None,
                appdata: Path | None = None) -> bool:
    home = _home(home)
    if (home / ".trae-cn").is_dir():
        return True
    if appdata is not None:
        return (Path(appdata) / "Trae CN").is_dir()
    import os
    roaming = os.environ.get("APPDATA")
    return bool(roaming) and (Path(roaming) / "Trae CN").is_dir()


def trae_hooks_path(home: Path | None = None) -> Path:
    return _home(home) / ".trae-cn" / "hooks.json"


def trae_installed(home: Path | None = None) -> bool:
    return _json_hooks_installed(trae_hooks_path(home))


def trae_install(home: Path | None = None) -> dict:
    script = _write_hook_script(TRAE_CN.id, "Trae CN", TRAE_CN.source,
                                "trae.notification")
    entries = {
        event: {"matcher": "",
                "hooks": [{"type": "command",
                           "command": _ps_command(script, bus_type),
                           "timeout": 10}]}
        for event, bus_type in _TRAE_HOOK_EVENTS.items()
    }
    return _json_hooks_install(TRAE_CN.id, trae_hooks_path(home),
                               entries, version_key=True)


def trae_uninstall(home: Path | None = None) -> dict:
    return _json_hooks_uninstall(TRAE_CN.id, trae_hooks_path(home))


# ---------------------------------------------------------------------
# Claude Code
# ---------------------------------------------------------------------
# Official hooks in ~/.claude/settings.json (user scope): Stop
# (Claude finished responding; exit 0 + no stdout = no objection,
# never blocks) and Notification (permission/idle prompts, matcher
# "" = all types). JSON on stdin with session_id/cwd. Exec-form
# command (command + args, no shell) so the script path needs no
# quoting in Git Bash or PowerShell. Settings are watched: new
# sessions pick hooks up; /hooks inside a session lists them.

CLAUDE_CODE = AdapterSpec(
    id="claude-code",
    name="Claude Code",
    description="任务完成、等待确认时通知 Agent",
    source="claude-code",
    event_types=("claude.task_stop", "claude.notification"),
    note="新开的 Claude Code 会话生效（会话里 /hooks 可查看）",
)

_CLAUDE_HOOK_EVENTS = {
    "Stop": "claude.task_stop",
    "Notification": "claude.notification",
}


def claude_detect(home: Path | None = None) -> bool:
    return (_home(home) / ".claude").is_dir()


def claude_settings_path(home: Path | None = None) -> Path:
    return _home(home) / ".claude" / "settings.json"


def claude_installed(home: Path | None = None) -> bool:
    return _json_hooks_installed(claude_settings_path(home))


def claude_install(home: Path | None = None) -> dict:
    script = _write_hook_script(CLAUDE_CODE.id, "Claude Code",
                                CLAUDE_CODE.source, "claude.notification")
    entries = {
        event: {"matcher": "",
                "hooks": [{"type": "command",
                           "command": "powershell",
                           "args": ["-NoProfile", "-ExecutionPolicy",
                                    "Bypass", "-File", str(script),
                                    "-EventType", bus_type],
                           "timeout": 10}]}
        for event, bus_type in _CLAUDE_HOOK_EVENTS.items()
    }
    return _json_hooks_install(CLAUDE_CODE.id,
                               claude_settings_path(home),
                               entries, version_key=False)


def claude_uninstall(home: Path | None = None) -> dict:
    return _json_hooks_uninstall(CLAUDE_CODE.id,
                                 claude_settings_path(home))


# ---------------------------------------------------------------------
# Codex
# ---------------------------------------------------------------------
# Official mechanism: top-level `notify` in ~/.codex/config.toml
# (user config only; project config ignores it). Codex runs the
# program on agent-turn-complete with one JSON argument appended
# (type/thread-id/turn-id/cwd/input-messages/last-assistant-message).
# notify is single-value: if the user (or Codex desktop itself)
# already configured one, we report a conflict and never overwrite.

CODEX = AdapterSpec(
    id="codex",
    name="Codex",
    description="每轮任务完成时通知 Agent",
    source="codex",
    event_types=("codex.task_stop",),
    note="新开的 Codex 会话生效；和 Codex 自己的通知一起工作，不覆盖它",
)

_CODEX_CONFLICT_NOTE = ("Codex 的通知配置不是常规格式，"
                        "没法和它一起工作，暂不能启用")

_NOTIFY_RE = re.compile(r"^\s*notify\s*=")


def codex_detect(home: Path | None = None) -> bool:
    return (_home(home) / ".codex").is_dir()


def codex_config_path(home: Path | None = None) -> Path:
    return _home(home) / ".codex" / "config.toml"


def _codex_notify_span(lines: list[str]) -> tuple[int, int] | None:
    """Line span [start, end) of the top-level notify assignment,
    or None. Only the section before the first [table] counts;
    a notify under a table is a different key. The value may be a
    multi-line array."""
    for i, line in enumerate(lines):
        if re.match(r"\s*\[", line):
            return None
        if _NOTIFY_RE.match(line):
            depth = 0
            seen_bracket = False
            for j in range(i, len(lines)):
                for ch in lines[j]:
                    if ch == "[":
                        depth += 1
                        seen_bracket = True
                    elif ch == "]":
                        depth -= 1
                if not seen_bracket or depth <= 0:
                    return (i, j + 1)
            return (i, len(lines))
    return None


def _codex_read(home: Path | None = None) -> tuple[Path, str, list[str]]:
    path = codex_config_path(home)
    text = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    return path, text, text.splitlines(keepends=True)


def _codex_notify_value(home: Path | None = None):
    """Parsed top-level notify value, or None if unset/unparseable."""
    path = codex_config_path(home)
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return data.get("notify")


def codex_installed(home: Path | None = None) -> bool:
    value = _codex_notify_value(home)
    return isinstance(value, list) and any(
        MARKER in str(v) for v in value)


def _codex_chainable(value) -> bool:
    return isinstance(value, list) and bool(value) and all(
        isinstance(v, str) and v for v in value)


def codex_conflict(home: Path | None = None) -> bool:
    # A foreign notify that is a plain argv list (Codex desktop
    # itself sets one for computer-use) is NOT a conflict: our
    # forwarder chains it, original runs first with same args.
    value = _codex_notify_value(home)
    return value is not None and not codex_installed(home) \
        and not _codex_chainable(value)


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def codex_install(home: Path | None = None) -> dict:
    path, text, lines = _codex_read(home)
    if text:
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            raise ValueError(
                f"{path} 不是有效的 TOML，未做任何修改") from None
    span = _codex_notify_span(lines)
    chained = None
    if span is not None:
        current = "".join(lines[span[0]:span[1]])
        if MARKER not in current:
            value = _codex_notify_value(home)
            if not _codex_chainable(value):
                raise ValueError(
                    f"{path} 的 notify 不是常规格式，"
                    "没法和它一起工作，未做任何修改")
            chained = list(value)
        else:
            # Reinstall of ours: keep chaining the original.
            saved = (_read_state().get(CODEX.id) or {}).get(
                "chained_notify")
            chained = list(saved) if _codex_chainable(saved) \
                else None
    script = _write_hook_script(CODEX.id, "Codex", CODEX.source,
                                "codex.task_stop", input_mode="arg",
                                chain_argv=chained)
    argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(script)]
    notify_line = ("notify = [" + ", ".join(_toml_string(a) for a in argv)
                   + "]\n")
    comment = "# FastMesh event listener (panel 监听 page manages this)\n"
    existed = path.is_file()
    backup = _backup(path)
    if span is not None:
        # Ours from a previous install: replace in place, and drop a
        # preceding comment line if it is also ours.
        start = span[0]
        if start > 0 and lines[start - 1] == comment:
            start -= 1
        new_lines = lines[:start] + [comment, notify_line] + lines[span[1]:]
    else:
        new_lines = [comment, notify_line] + lines
    new_text = "".join(new_lines)
    tomllib.loads(new_text)  # never write a config Codex can't parse
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_text, encoding="utf-8")
    _record_state(CODEX.id, installed=True, created_file=not existed,
                  chained_notify=chained)
    logger.info("adapter codex installed config=%s backup=%s",
                path, backup)
    return {"ok": True, "hooks_path": str(path),
            "backup": str(backup) if backup else None}


def codex_uninstall(home: Path | None = None) -> dict:
    path, text, lines = _codex_read(home)
    if not path.is_file():
        return {"ok": True, "removed": False}
    span = _codex_notify_span(lines)
    if span is None or MARKER not in "".join(lines[span[0]:span[1]]):
        return {"ok": True, "removed": False}
    backup = _backup(path)
    start = span[0]
    comment = "# FastMesh event listener (panel 监听 page manages this)\n"
    if start > 0 and lines[start - 1] == comment:
        start -= 1
    state = (_read_state().get(CODEX.id) or {})
    chained = state.get("chained_notify")
    restore = ""
    if _codex_chainable(chained):
        # Put the original notify back exactly as a value.
        restore = ("notify = [" + ", ".join(
            _toml_string(a) for a in chained) + "]\n")
    new_text = "".join(lines[:start] + [restore] + lines[span[1]:])
    if state.get("created_file") and not new_text.strip():
        path.unlink()
    else:
        tomllib.loads(new_text)
        path.write_text(new_text, encoding="utf-8")
    _record_state(CODEX.id, installed=False)
    logger.info("adapter codex uninstalled config=%s backup=%s",
                path, backup)
    return {"ok": True, "removed": True,
            "backup": str(backup) if backup else None}


# ---------------------------------------------------------------------
# Cursor
# ---------------------------------------------------------------------
# Official hooks in ~/.cursor/hooks.json: {"version": 1, "hooks":
# {"stop": [{"command": ...}]}}. stop fires when the agent loop
# ends; stdin JSON carries status completed/aborted/error and
# loop_count (kept in payload), plus conversation_id/workspace_roots.
# Printing nothing = no follow-up message. Cursor watches the file
# and reloads on save; restart Cursor if a change doesn't take.

CURSOR = AdapterSpec(
    id="cursor",
    name="Cursor",
    description="任务完成（或中止/出错）时通知 Agent",
    source="cursor",
    event_types=("cursor.task_stop",),
    note="保存即热加载，没生效就重启 Cursor",
)


def cursor_detect(home: Path | None = None,
                  appdata: Path | None = None) -> bool:
    home = _home(home)
    if (home / ".cursor").is_dir():
        return True
    if appdata is not None:
        return (Path(appdata) / "Cursor").is_dir()
    import os
    roaming = os.environ.get("APPDATA")
    return bool(roaming) and (Path(roaming) / "Cursor").is_dir()


def cursor_hooks_path(home: Path | None = None) -> Path:
    return _home(home) / ".cursor" / "hooks.json"


def cursor_installed(home: Path | None = None) -> bool:
    return _json_hooks_installed(cursor_hooks_path(home))


def cursor_install(home: Path | None = None) -> dict:
    script = _write_hook_script(CURSOR.id, "Cursor", CURSOR.source,
                                "cursor.task_stop")
    entries = {"stop": {"command": _ps_command(script, "cursor.task_stop"),
                        "timeout": 10}}
    return _json_hooks_install(CURSOR.id, cursor_hooks_path(home),
                               entries, version_key=True)


def cursor_uninstall(home: Path | None = None) -> dict:
    return _json_hooks_uninstall(CURSOR.id, cursor_hooks_path(home))


# ---------------------------------------------------------------------
# WorkBuddy
# ---------------------------------------------------------------------
# WorkBuddy desktop runs the CodeBuddy engine: user-level hooks in
# ~/.workbuddy/settings.json, Claude-Code-shaped (matcher groups,
# stdin JSON with session_id/transcript_path), Stop + Notification
# verified to fire in the desktop app. Hook config is cached at
# startup: after toggling, the user must fully quit WorkBuddy
# (closing the window only hides it) and reopen it.

WORKBUDDY = AdapterSpec(
    id="workbuddy",
    name="WorkBuddy",
    description="任务完成、等待确认时通知 Agent",
    source="workbuddy",
    event_types=("workbuddy.task_stop", "workbuddy.notification"),
    note="改完需完全退出 WorkBuddy 再打开才生效（关窗不算退出）",
)

_WORKBUDDY_HOOK_EVENTS = {
    "Stop": "workbuddy.task_stop",
    "Notification": "workbuddy.notification",
}


def workbuddy_detect(home: Path | None = None,
                     appdata: Path | None = None) -> bool:
    home = _home(home)
    if (home / ".workbuddy").is_dir():
        return True
    if appdata is not None:
        return (Path(appdata) / "WorkBuddy").is_dir()
    import os
    roaming = os.environ.get("APPDATA")
    return bool(roaming) and (Path(roaming) / "WorkBuddy").is_dir()


def workbuddy_settings_path(home: Path | None = None) -> Path:
    return _home(home) / ".workbuddy" / "settings.json"


def workbuddy_installed(home: Path | None = None) -> bool:
    return _json_hooks_installed(workbuddy_settings_path(home))


def workbuddy_install(home: Path | None = None) -> dict:
    script = _write_hook_script(WORKBUDDY.id, "WorkBuddy",
                                WORKBUDDY.source,
                                "workbuddy.notification")
    entries = {
        event: {"matcher": "",
                "hooks": [{"type": "command",
                           "command": _ps_command(script, bus_type),
                           "timeout": 10}]}
        for event, bus_type in _WORKBUDDY_HOOK_EVENTS.items()
    }
    return _json_hooks_install(WORKBUDDY.id,
                               workbuddy_settings_path(home),
                               entries, version_key=False)


def workbuddy_uninstall(home: Path | None = None) -> dict:
    return _json_hooks_uninstall(WORKBUDDY.id,
                                 workbuddy_settings_path(home))


# ---------------------------------------------------------------------
# MiniMax Code
# ---------------------------------------------------------------------
# Official local-plugin mechanism: a package directory under
# ~/.minimax/plugins/ with .minimax-plugin/plugin.json declaring
# hooks/hooks.json (Stop + PermissionRequest, stdin JSON with
# session_id/cwd). Local plugins are discovered and enabled by
# default; a new turn picks up changes. We generate the whole
# package (it is ours alone, marked by name), and uninstalling
# removes exactly that directory. A foreign directory with our
# name is a conflict and is never overwritten.

MINIMAX = AdapterSpec(
    id="minimax",
    name="MiniMax Code",
    description="任务完成、等待批准时通知 Agent",
    source="minimax",
    event_types=("minimax.task_stop", "minimax.notification"),
    note="本地插件形式安装，新回合起生效；没生效就重启 MiniMax Code",
)

_MINIMAX_PLUGIN_NAME = "fastmesh1211-listener"
_MINIMAX_HOOK_EVENTS = {
    "Stop": "minimax.task_stop",
    "PermissionRequest": "minimax.notification",
}


def minimax_detect(home: Path | None = None,
                   appdata: Path | None = None) -> bool:
    home = _home(home)
    if (home / ".minimax").is_dir():
        return True
    if appdata is not None:
        return (Path(appdata) / "MiniMax").is_dir()
    import os
    roaming = os.environ.get("APPDATA")
    return bool(roaming) and (Path(roaming) / "MiniMax").is_dir()


def minimax_plugin_dir(home: Path | None = None) -> Path:
    return _home(home) / ".minimax" / "plugins" / _MINIMAX_PLUGIN_NAME


def _minimax_manifest_name(home: Path | None = None) -> str | None:
    path = minimax_plugin_dir(home) / ".minimax-plugin" / "plugin.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    name = data.get("name") if isinstance(data, dict) else None
    return name if isinstance(name, str) else None


def minimax_installed(home: Path | None = None) -> bool:
    return _minimax_manifest_name(home) == _MINIMAX_PLUGIN_NAME


def minimax_conflict(home: Path | None = None) -> bool:
    plugin_dir = minimax_plugin_dir(home)
    return plugin_dir.is_dir() and not minimax_installed(home)


def _png_icon() -> bytes:
    """Small solid-blue PNG for the plugin manifest (icon is a
    required field). Generated, no binary asset to ship."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    size = 64
    raw = b"".join(b"\x00" + bytes((37, 99, 235, 255)) * size
                   for _ in range(size))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size,
                                         8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def minimax_install(home: Path | None = None) -> dict:
    plugin_dir = minimax_plugin_dir(home)
    if minimax_conflict(home):
        raise ValueError(
            f"{plugin_dir} 已存在且不是 FastMesh 的插件，未做任何修改")
    existed = plugin_dir.is_dir()
    script_rel = f"scripts/{MARKER}.ps1"
    hooks = {
        event: [{"hooks": [{
            "type": "command",
            "command": (f'powershell -NoProfile -ExecutionPolicy Bypass'
                        f' -File "${{PLUGIN_ROOT}}/{script_rel}"'
                        f' -EventType {bus_type}'),
            "commandWindows": (
                f'powershell -NoProfile -ExecutionPolicy Bypass'
                f' -File "${{PLUGIN_ROOT}}\\{script_rel.replace("/", chr(92))}"'
                f' -EventType {bus_type}'),
            "timeout": 10,
        }]}]
        for event, bus_type in _MINIMAX_HOOK_EVENTS.items()
    }
    manifest = {
        "schemaVersion": 1,
        "name": _MINIMAX_PLUGIN_NAME,
        "displayName": "FastMesh Listener",
        "version": "1.0.0",
        "description": ("Reports MiniMax Code task completion and "
                        "permission requests to the local FastMesh "
                        "event bus."),
        "author": "FastMesh",
        "icon": "icon.png",
        "category": "Code",
        "exampleQueries": ["FastMesh 监听 MiniMax Code 任务完成"],
        "apps": [],
        "mcpServers": [],
        "skills": [],
        "hooks": ["hooks/hooks.json"],
    }
    (plugin_dir / ".minimax-plugin").mkdir(parents=True, exist_ok=True)
    (plugin_dir / "hooks").mkdir(parents=True, exist_ok=True)
    (plugin_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (plugin_dir / ".minimax-plugin" / "plugin.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    (plugin_dir / "hooks" / "hooks.json").write_text(
        json.dumps({"hooks": hooks}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    (plugin_dir / script_rel).write_text(
        _render_hook_script("MiniMax Code", MINIMAX.source,
                            "minimax.notification"),
        encoding="utf-8")
    (plugin_dir / "icon.png").write_bytes(_png_icon())
    _record_state(MINIMAX.id, installed=True, created_file=not existed)
    logger.info("adapter minimax installed plugin=%s", plugin_dir)
    return {"ok": True, "hooks_path": str(plugin_dir), "backup": None}


def minimax_uninstall(home: Path | None = None) -> dict:
    plugin_dir = minimax_plugin_dir(home)
    if not plugin_dir.is_dir():
        return {"ok": True, "removed": False}
    if not minimax_installed(home):
        raise ValueError(
            f"{plugin_dir} 不是 FastMesh 的插件，未做任何修改")
    import shutil
    shutil.rmtree(plugin_dir)
    _record_state(MINIMAX.id, installed=False)
    logger.info("adapter minimax uninstalled plugin=%s", plugin_dir)
    return {"ok": True, "removed": True, "backup": None}


# ---------------------------------------------------------------------
# OpenCode
# ---------------------------------------------------------------------
# Official plugin system: JS/TS files in ~/.config/opencode/plugins/
# are auto-loaded at startup; the generic `event` hook receives
# lifecycle events, session.idle = turn complete, session.error =
# session failed. We generate one marked plugin file that forwards
# those two events to the bus (fetch, file-drop fallback). A foreign
# file with our name is a conflict and is never overwritten.

OPENCODE = AdapterSpec(
    id="opencode",
    name="OpenCode",
    description="任务完成、会话出错时通知 Agent",
    source="opencode",
    event_types=("opencode.session_idle", "opencode.session_error"),
    note="插件形式安装，重启 OpenCode 后生效",
)

_OPENCODE_EVENT_MAP = {
    "session.idle": "opencode.session_idle",
    "session.execution.succeeded": "opencode.session_idle",
    "session.error": "opencode.session_error",
}


def opencode_detect(home: Path | None = None,
                    appdata: Path | None = None) -> bool:
    home = _home(home)
    if (home / ".config" / "opencode").is_dir():
        return True
    if appdata is not None:
        return (Path(appdata) / "ai.opencode.desktop").is_dir()
    import os
    roaming = os.environ.get("APPDATA")
    return bool(roaming) and (Path(roaming)
                              / "ai.opencode.desktop").is_dir()


def opencode_plugin_path(home: Path | None = None) -> Path:
    return (_home(home) / ".config" / "opencode" / "plugins"
            / f"{MARKER}.js")


def opencode_installed(home: Path | None = None) -> bool:
    path = opencode_plugin_path(home)
    if not path.is_file():
        return False
    try:
        return MARKER in path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def opencode_conflict(home: Path | None = None) -> bool:
    return (opencode_plugin_path(home).is_file()
            and not opencode_installed(home))


def _render_opencode_plugin() -> str:
    inbox_dir_raw = str(inbox_dir()).replace("\\", "\\\\")
    mapping = json.dumps(_OPENCODE_EVENT_MAP)
    # OpenCode 2.6 loads server plugins through the V2 contract:
    # default export with an id and setup/effect. V1 named-function
    # plugins fail with PluginModule.LoadError (Missing key ["default"]).
    return f"""// {MARKER}: FastMesh event forwarder for OpenCode (V2 plugin API).
// Generated by the FastMesh panel (监听 page). Do not edit.
import {{ appendFile, mkdir }} from "node:fs/promises";

const EVENT_MAP = {mapping};
const INGEST_URL = "{_ingest_url()}";
const INBOX_DIR = "{inbox_dir_raw}";

// Plugin instances for each loaded location run in separate module
// realms; share the recent-event cache on globalThis and send the
// mapped bus type as dedupe_key so one completion emits exactly one
// event (session.idle + session.execution.succeeded collapse), with
// the session's real directory as cwd. The server enforces the same
// key for 20s across processes/realms.
const RECENT = globalThis.__fastmesh1211Recent
  || (globalThis.__fastmesh1211Recent = new Map());

function isDuplicate(key) {{
  const now = Date.now();
  for (const [k, ts] of RECENT) {{
    if (now - ts > 10000) RECENT.delete(k);
  }}
  if (RECENT.has(key)) return true;
  RECENT.set(key, now);
  return false;
}}

async function forward(event, ctx) {{
  try {{
    const type = EVENT_MAP[event?.type];
    if (!type) return;
    const props = event.data ?? event.properties ?? {{}};
    const sessionId = props.sessionID ?? props.sessionId ?? null;
    // Key on the MAPPED bus type, so session.idle and
    // session.execution.succeeded (both -> opencode.session_idle)
    // collapse into one completion event.
    const key = `${{type}}|${{sessionId ?? ""}}`;
    if (isDuplicate(key)) return;
    let cwd = event.location?.directory ?? ctx.location?.directory ?? null;
    try {{
      const session = sessionId && ctx.session?.get
        ? await ctx.session.get({{ sessionID: sessionId }})
        : null;
      cwd = session?.location?.directory ?? session?.directory ?? cwd;
    }} catch {{}}
    const body = JSON.stringify({{
      source: "opencode",
      type,
      session_id: sessionId,
      cwd,
      dedupe_key: key,
      payload: {{ event_type: event.type, properties: props }},
    }});
    try {{
      const resp = await fetch(INGEST_URL, {{
        method: "POST",
        headers: {{"Content-Type": "application/json; charset=utf-8"}},
        body,
        signal: AbortSignal.timeout(5000),
      }});
      if (!resp.ok) throw new Error(String(resp.status));
    }} catch {{
      const inbox = `${{INBOX_DIR}}\\${{process.pid}}-${{Date.now()}}-` +
        `${{Math.random().toString(16).slice(2)}}.jsonl`;
      await mkdir(INBOX_DIR, {{ recursive: true }}).catch(() => {{}});
      await appendFile(inbox, body + "\\n", "utf8").catch(() => {{}});
    }}
  }} catch {{}}
}}

export default {{
  id: "{MARKER}",
  setup(ctx) {{
    const controller = new AbortController();
    void (async () => {{
      const stream = ctx.event.subscribe({{ signal: controller.signal }});
      for await (const event of stream) {{
        await forward(event, ctx);
      }}
    }})().catch(() => {{}});
    return () => controller.abort();
  }},
}};
"""


def opencode_install(home: Path | None = None) -> dict:
    path = opencode_plugin_path(home)
    if opencode_conflict(home):
        raise ValueError(f"{path} 已存在且不是 FastMesh 的插件，"
                         "未做任何修改")
    existed = path.is_file()
    backup = _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render_opencode_plugin(), encoding="utf-8")
    _record_state(OPENCODE.id, installed=True, created_file=not existed)
    logger.info("adapter opencode installed plugin=%s backup=%s",
                path, backup)
    return {"ok": True, "hooks_path": str(path),
            "backup": str(backup) if backup else None}


def opencode_uninstall(home: Path | None = None) -> dict:
    path = opencode_plugin_path(home)
    if not path.is_file():
        return {"ok": True, "removed": False}
    if not opencode_installed(home):
        raise ValueError(f"{path} 不是 FastMesh 的插件，未做任何修改")
    backup = _backup(path)
    path.unlink()
    _record_state(OPENCODE.id, installed=False)
    logger.info("adapter opencode uninstalled plugin=%s backup=%s",
                path, backup)
    return {"ok": True, "removed": True,
            "backup": str(backup) if backup else None}


# ---------------------------------------------------------------------
# 豆包 (Doubao) -- detected but unsupported
# ---------------------------------------------------------------------
# Doubao desktop has no local hook config: plugin hooks exist only
# inside personal plugins installed through the app/platform, and
# are not guaranteed to run. Its local data is a browser profile
# plus empty chat workspace folders -- no reliable completion
# marker to watch. Rather than fake it with fragile watching, the
# adapter reports unsupported with the reason in the panel.

DOUBAO = AdapterSpec(
    id="doubao",
    name="豆包",
    description="豆包没有本地钩子接口，暂不能监听任务完成",
    source="doubao",
    event_types=(),
    note="豆包的插件钩子需在应用内装个人插件且不保证运行，暂不支持",
    supported=False,
)


def doubao_detect(home: Path | None = None,
                  appdata: Path | None = None,
                  localappdata: Path | None = None) -> bool:
    home = _home(home)
    if (home / "Doubao").is_dir():
        return True
    import os
    roaming = Path(appdata) if appdata else (
        Path(os.environ["APPDATA"]) if os.environ.get("APPDATA")
        else None)
    local = Path(localappdata) if localappdata else (
        Path(os.environ["LOCALAPPDATA"])
        if os.environ.get("LOCALAPPDATA") else None)
    return bool((roaming and (roaming / "Doubao").is_dir())
                or (local and (local / "Doubao").is_dir()))


def doubao_installed(home: Path | None = None) -> bool:
    return False


def doubao_install(home: Path | None = None) -> dict:
    raise ValueError("豆包没有本地钩子接口，暂不能启用监听")


def doubao_uninstall(home: Path | None = None) -> dict:
    return {"ok": True, "removed": False}


# ---------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------

@dataclass(frozen=True)
class _Adapter:
    spec: AdapterSpec
    detect: object
    installed: object
    install: object
    uninstall: object
    conflict: object = None


ADAPTERS: dict[str, _Adapter] = {
    TRAE_CN.id: _Adapter(TRAE_CN, trae_detect, trae_installed,
                         trae_install, trae_uninstall),
    CLAUDE_CODE.id: _Adapter(CLAUDE_CODE, claude_detect, claude_installed,
                             claude_install, claude_uninstall),
    CODEX.id: _Adapter(CODEX, codex_detect, codex_installed,
                       codex_install, codex_uninstall,
                       conflict=codex_conflict),
    CURSOR.id: _Adapter(CURSOR, cursor_detect, cursor_installed,
                        cursor_install, cursor_uninstall),
    WORKBUDDY.id: _Adapter(WORKBUDDY, workbuddy_detect,
                           workbuddy_installed, workbuddy_install,
                           workbuddy_uninstall),
    MINIMAX.id: _Adapter(MINIMAX, minimax_detect, minimax_installed,
                         minimax_install, minimax_uninstall,
                         conflict=minimax_conflict),
    OPENCODE.id: _Adapter(OPENCODE, opencode_detect, opencode_installed,
                          opencode_install, opencode_uninstall,
                          conflict=opencode_conflict),
    DOUBAO.id: _Adapter(DOUBAO, doubao_detect, doubao_installed,
                        doubao_install, doubao_uninstall),
}

_CONFLICT_NOTES = {
    CODEX.id: _CODEX_CONFLICT_NOTE,
    MINIMAX.id: "同名插件目录已存在且不是 FastMesh 的，为不覆盖它暂不能启用",
    OPENCODE.id: "同名插件文件已存在且不是 FastMesh 的，为不覆盖它暂不能启用",
}


def list_adapters() -> list[dict]:
    out = []
    for adapter in ADAPTERS.values():
        try:
            detected = bool(adapter.detect())
        except Exception:
            detected = False
        try:
            installed = bool(adapter.installed())
        except Exception:
            installed = False
        conflict = False
        if adapter.conflict is not None:
            try:
                conflict = bool(adapter.conflict()) and not installed
            except Exception:
                conflict = False
        note = adapter.spec.note
        if conflict:
            note = _CONFLICT_NOTES.get(adapter.spec.id, note)
        out.append({
            "id": adapter.spec.id,
            "name": adapter.spec.name,
            "description": adapter.spec.description,
            "source": adapter.spec.source,
            "event_types": list(adapter.spec.event_types),
            "detected": detected,
            "enabled": installed,
            "conflict": conflict,
            "supported": adapter.spec.supported,
            "note": note,
        })
    return out


def set_adapter(adapter_id: str, enabled: bool) -> dict:
    adapter = ADAPTERS.get(adapter_id)
    if adapter is None:
        raise KeyError(adapter_id)
    result = adapter.install() if enabled else adapter.uninstall()
    return {**result, "id": adapter_id, "enabled": bool(enabled)}



def make_router():
    """FastAPI router (service process only; see module import note)."""
    from fastapi import APIRouter, Depends, HTTPException

    from .security import require_auth

    router = APIRouter()

    @router.get("/events/adapters", dependencies=[Depends(require_auth)])
    def adapters_list():
        return {"adapters": list_adapters()}

    @router.post("/events/adapters/{adapter_id}/enable",
                 dependencies=[Depends(require_auth)])
    def adapter_enable(adapter_id: str):
        return _set(adapter_id, True)

    @router.post("/events/adapters/{adapter_id}/disable",
                 dependencies=[Depends(require_auth)])
    def adapter_disable(adapter_id: str):
        return _set(adapter_id, False)

    def _set(adapter_id: str, enabled: bool) -> dict:
        try:
            return set_adapter(adapter_id, enabled)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail=f"unknown adapter: {adapter_id}") from None
        except ValueError as exc:
            raise HTTPException(status_code=400,
                                detail=str(exc)) from None

    return router

"""MCP adapter for FastMesh1211 (stdio transport).

Wraps the HTTP API as MCP tools so MCP-capable agents can operate the
PC without speaking HTTP themselves. Configuration is the same as the
Python client: FASTMESH1211_URL and FASTMESH1211_AGENT_ID.
Identity is this device's owner-approved overlay binding
(first run: register via the SDK/HTTP, owner approves in the
panel); there is no secret to configure. Tasks are owned by
your agent and the GUI lease arbitrates between agents
(409 GUI_BUSY names the holder — do not retry-loop).

Requires the optional dependency:  pip install "fastmesh1211[mcp]"
Run:  fastmesh1211-mcp

Tool groups: every listed tool costs context on every turn, so
the model only sees what this agent lacks elsewhere. Modules:
gui = observe/act/act_sequence/intent/wait_for/wait_event/
screenshot (everyone), shell = exec, fs = file.
FASTMESH1211_MCP_TOOLS accepts
gui | gui+shell | gui+fs | gui+shell+fs | core (default,
= gui+shell+fs) | advanced (canonical extras) | legacy (old
alias names) | all (core+advanced) | everything (all 61 tools);
add +legacy to any module set for old names. Agents with official
device tools + SSH should run gui; add shell/fs only for the
channel they actually lack. The owner picks the module set at
binding time — the model never self-reports. Trimming only saves
tokens; server-side capability checks are unchanged.
"""
from __future__ import annotations

import base64
import os
from collections.abc import Callable
from typing import Any

from .client import FastMesh1211Client, FastMesh1211Error
from .util import line_count, truncate


def _proxy_from_env() -> str | None:
    """Optional explicit proxy for tunnelled setups (agent-side only)."""
    return os.environ.get("FASTMESH1211_PROXY") or None


def make_client() -> FastMesh1211Client:
    return FastMesh1211Client(proxy=_proxy_from_env())


def _guard(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Surface USER_TAKEOVER (HTTP 423) as readable tool output with
    the instruction, not a bare error the Agent might retry."""
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except FastMesh1211Error as exc:
            if exc.code in ("USER_TAKEOVER", "GUI_BUSY"):
                # Conflict hint: owner (423) vs other task (409).
                detail = {}
                try:
                    import json as _j
                    detail = _j.loads(exc.body)
                except Exception:
                    pass
                return {
                    "ok": False,
                    "code": exc.code,
                    "conflict_kind": detail.get("conflict_kind"),
                    "holder": detail.get("holder"),
                    "holder_agent_id": detail.get("holder_agent_id"),
                    "holder_display_name":
                        detail.get("holder_display_name"),
                    "holder_task_id": detail.get("holder_task_id"),
                    "holder_task_title":
                        detail.get("holder_task_title"),
                    "do_not_retry": True,
                    "epoch": exc.epoch,
                    "instruction": exc.instruction or exc.message,
                    "wait_endpoint": exc.wait_endpoint
                    or detail.get("wait_endpoint")
                    or "/gui/wait-resume",
                }
            if exc.code == "STALE_EPOCH":
                return {
                    "ok": False,
                    "code": "STALE_EPOCH",
                    "epoch": exc.epoch,
                    "instruction": exc.instruction or exc.message,
                }
            raise
    return wrapped


def tool_functions(client: FastMesh1211Client) -> dict[str, Callable[..., Any]]:
    """Map of MCP tool name -> callable. Pure mapping, easy to test."""

    def screenshot(format: str = "jpeg",
                   detail: str | None = None,
                   quality: int | None = None,
                   max_width: int | None = None, monitor: int = 1,
                   x: int | None = None, y: int | None = None,
                   width: int | None = None, height: int | None = None,
                   brief: bool = False) -> dict:
        # Standard tier default (960px q60) server-side;
        # detail="high" or explicit quality/max_width upgrades.
        params = {"format": format, "detail": detail,
                  "quality": quality,
                  "max_width": max_width, "monitor": monitor,
                  "x": x, "y": y, "width": width, "height": height}
        if brief:
            params["brief"] = 1
        data = client.screenshot(**params)
        if isinstance(data, dict):
            return data
        return {"format": format, "bytes": len(data),
                "base64": base64.b64encode(data).decode("ascii")}

    def result_get(result_id: str) -> dict:
        data = client.result(result_id)
        return {"result_id": result_id, "bytes": len(data),
                "base64": base64.b64encode(data).decode("ascii")}

    def file_download(path: str) -> dict:
        data = client.file_download(path)
        return {"path": path, "bytes": len(data),
                "base64": base64.b64encode(data).decode("ascii")}

    def file_upload(path: str, base64_content: str) -> dict:
        return client.file_upload_raw(path, base64.b64decode(base64_content))

    def exec_stream(program: str, args: list | None = None,
                    cwd: str | None = None, timeout: int = 300,
                    request_id: str | None = None,
                    after_seq: int = 0) -> dict:
        # MCP tool calls return once, so the stream is collected into a
        # transcript; use the HTTP /exec/stream or the CLI --stream for
        # truly incremental output.
        events = list(client.exec_stream(
            program, args or [], cwd=cwd, timeout=timeout,
            request_id=request_id, after_seq=after_seq))
        exit_event = next((e for e in reversed(events)
                           if e["type"] == "exit"), {})
        raw_out = "\n".join(e["line"] for e in events
                             if e["type"] == "stdout")
        raw_err = "\n".join(e["line"] for e in events
                             if e["type"] == "stderr")
        out, out_trunc = truncate(raw_out)
        err, err_trunc = truncate(raw_err)
        return {
            "task_id": exit_event.get("task_id"),
            "returncode": exit_event.get("returncode"),
            "status": exit_event.get("status"),
            "error": exit_event.get("error"),
            # Same head+tail budget as /exec; full text via the
            # task output file / GET /tasks/{id}/output.
            "stdout": out, "stderr": err,
            "stdout_truncated": out_trunc,
            "stderr_truncated": err_trunc,
            "stdout_lines": line_count(raw_out),
            "stderr_lines": line_count(raw_err),
            "events": len(events),
        }

    tools = {
        "health": client.health,
        "snapshot": client.snapshot,
        "observe": client.observe,
        "act": client.act,
        "sequence": client.sequence,
        "state": client.state,
        "system": client.system,
        "windows": client.windows,
        "screen": client.screen,
        "focus": client.focus,
        "screenshot": screenshot,
        "click": client.click,
        "move": client.move,
        "scroll": client.scroll,
        "drag": client.drag,
        "type_text": client.type_text,
        "key": lambda keys: client.key(*keys),
        "clipboard_get": client.clipboard_get,
        "clipboard_set": client.clipboard_set,
        "virtual_clipboard_get": client.virtual_clipboard_get,
        "virtual_clipboard_set": client.virtual_clipboard_set,
        "virtual_clipboard_clear": client.virtual_clipboard_clear,
        "virtual_clipboard_paste": client.virtual_clipboard_paste,
        "launch": client.launch,
        "exec": client.exec,
        "task": client.task,
        "task_events": client.task_events,
        "files_list": client.files_list,
        "file_download": file_download,
        "file_upload": file_upload,
        "elements": client.elements,
        "element_click": lambda **kw: client.element_click(**kw),
        "element_focus": lambda **kw: client.element_focus(**kw),
        "exec_stream": exec_stream,
        "file_stat": client.file_stat,
        "control_state": client.control_state,
        "wait_resume": client.wait_resume,
        "request_resume": client.request_resume,
        "events": client.events,
        "wait_event": client.wait_event,
        "adapters": client.adapters,
        "wait_for": client.wait_for,
        "protocol_task": client.protocol_task,
        "intent": client.intent,
        "operations": client.operations,
        "derived_activity": client.derived_activity,
        "set_intent": client.set_intent,
        "timeline": client.timeline,
        "stats": client.stats,
        "text_read": client.text_read,
        "text_write": client.text_write,
        "window_action": client.window_action,
        "window_close": client.window_close,
        "processes": client.processes,
        "process_kill": client.process_kill,
        "agent_me": client.agent_me,
        "agents": client.agents,
        "gui_lease": client.gui_lease,
        "release_gui_lease": client.release_gui_lease,
        "act_sequence": client.act_sequence,
        "file": client.file,
        "result_get": result_get,
    }
    return {name: _guard(fn) for name, fn in tools.items()}


TOOL_DESCRIPTIONS = {
    "health": "Diagnose connectivity only; never chain health+snapshot (snapshot implies health).",
    "snapshot": "Lean snapshot (implies health): foreground window+window_count/focus/epoch/lease. include=windows,elements,screenshot on demand; detail=1 full windows. probe=True+since: ~250B {unchanged:true} when nothing changed (L0 check), full snapshot otherwise.",
    "sequence": "Ordered input ops in ONE request (move/click/drag/scroll/key/type/wait), all validated upfront. Takeover aborts rest (stopped_at+results). Pass expected_epoch; request_id = safe retry, never re-runs.",
    "state": "Desktop state (normal/locked/secure), foreground, monitors. Locked/secure: stop, ask user.",
    "system": "CPU/memory/disks/top processes.",
    "windows": "Visible windows: rect/minimized/foreground.",
    "screen": "Screen size, DPI, monitors.",
    "focus": "Foreground a window by hwnd/title_contains/process.",
    "screenshot": "Screenshot base64; elements first via observe. Ladder: detail=low or roi, then standard 960/q60, high if unreadable. brief=True: store image, return result_id+size.",
    "observe": "Observe: envelope+elements+element_refs; repeat=delta, since=''=full; filters role/name_contains/visible/enabled=candidates; probe=True: ~250B unchanged shortcut; brief=True: stored, summary+result_id.",
    "act": "Act click|type|key|element_click|element_focus(element_ref or name/automation_id/control_type selector; unique match executes, ambiguous=candidates, clear target may skip observe). Effect+envelope back, delta vs last observe. Stale ref: re-observe.",
    "click": "Click x,y (physical px; button, clicks 1|2). request_id = safe retry.",
    "move": "Move mouse to x,y.",
    "scroll": "Scroll at x,y by amount (sign=direction), optional horizontal.",
    "drag": "Drag x1,y1 to x2,y2 over duration s.",
    "type_text": "Type into focused window (confirm focus first). request_id = safe retry.",
    "key": "Key chord, e.g. keys=['ctrl','c'].",
    "clipboard_get": "Read system clipboard. Private; never log.",
    "clipboard_set": "Set system clipboard; restore original after.",
    "virtual_clipboard_get": "Read YOUR per-agent virtual clipboard (never owner's).",
    "virtual_clipboard_set": "Write YOUR virtual clipboard. Prefer over system clipboard.",
    "virtual_clipboard_clear": "Clear YOUR virtual clipboard.",
    "virtual_clipboard_paste": "Paste YOUR virtual clipboard (temp swap; owner's restored).",
    "launch": "Launch detached, optional wait for window title. request_id = no second copy.",
    "exec": "Run program (no shell), returns task_id. wait_seconds waits inline. Inline stdout/stderr = head+tail ~2KB each + total lines; full in stdout_file/stderr_file. request_id = safe retry (diff payload 409). detached for GUI/long-lived.",
    "task": "Exec task status/output by task_id; wait>0 long-polls. Output head+tail; full via stdout_file.",
    "task_events": "Task stream events past after_seq (resume); wait>0 blocks for next/finish.",
    "files_list": "List a directory.",
    "file_download": "Download small file as base64; large files not via tunnel.",
    "file_upload": "Upload small file from base64; large via chunked client/CLI.",
    "elements": "UIA elements of a window (name/type/automation_id/rect). Prefer over screenshot coords. Elevated = 403.",
    "element_click": "Click element by name/automation_id/type (Invoke, coord fallback). 404 absent, 409 ambiguous.",
    "element_focus": "Focus element by name/automation_id/type.",
    "exec_stream": "Run + collect streamed output (head+tail truncated, total lines given). request_id+after_seq resumes a dropped stream.",
    "file_stat": "Stat file/dir (size/mtime, optional sha256).",
    "control_state": "Desktop owner: normal/user_takeover/resuming. Takeover: stop GUI, wait_resume.",
    "wait_resume": "Long-poll until user lets you continue (denied/dismissed wakes early). Then re-observe; never reuse old coords.",
    "request_resume": "Ask once to resume after takeover (allow/deny dialog), then wait_resume. Denied/cooldown: keep waiting, no spam.",
    "events": "Software hook events; since=last id, filter source/type.",
    "wait_event": "Long-poll local software events (GET /events/wait; since=last id, timeout<=300). Use instead of polling /events.",
    "adapters": "Local software hook adapters: detected/enabled/event types. Toggle in panel.",
    "intent": "Small ops, no Task needed (server auto-Operation): L1 open_app_and_wait|focus_window|wait_for|observe_readonly; L2 fill_form(never submits)|copy_reply|activate_element. Submit/pay/delete/send = L3 owner panel confirm. Generic click/type never L1.",
    "protocol_task": "OPTIONAL explicit Task (subtask/long/owner-visible): start(title), subtask via parent_task_id+claimed_actor_id. complete blocked by open children. HTTP 200 != success.",
    "operations": "Recent auto Operations + verification category (session grouping display-only).",
    "derived_activity": "Provable per-agent activity from operations. Never thinking state.",
    "set_intent": "Optional one-line bubble intent. Display only, no penalty if absent.",
    "timeline": "Slim operation rows + sessions + stats totals. detail=1 full evidence.",
    "stats": "Server-derived counts, slim default; detail=1 per-task/instances.",
    "text_read": "Read UTF-8 text file (1MB cap) + sha256.",
    "text_write": "Atomic UTF-8 write; expected_hash guards (409); request_id safe retry.",
    "window_action": "Focus/minimize/maximize/restore by hwnd (pid guard vs reuse).",
    "window_close": "Ask window to close (WM_CLOSE, not kill); waits for it to vanish.",
    "processes": "Processes: pid/name/create_time.",
    "process_kill": "Kill by pid+create_time only (reuse=409). Destructive: confirm first.",
    "agent_me": "Your identity/capabilities + GUI lease holder. Capability denied = 403, do not work around.",
    "agents": "Agents: last request, current task, derived activity, lease holder.",
    "gui_lease": "GUI lease holder (agent/instance/idle s) or null. Binds actor+instance.",
    "release_gui_lease": "Release YOUR GUI lease (auto after 5min idle/takeover).",
    "act_sequence": "Steps in one trip (max 20, wait<=30s): act steps (element_click finds by name/ref), wait(condition,timeout<=30), verify(after,wait_ms). Fail stops; request_id dedupe, never replayed.",
    "file": "action=list|read|write|stat|download. Write atomic, expected_hash guard, request_id safe. Large files not via tunnel.",
    "wait_for": "Long-poll condition server-side (max 120s): window_exists|window_gone|window_title|element_exists|event|control_state. Inside act_sequence use action=wait.",
    "result_get": "Fetch a stored observe/screenshot payload by result_id (10 min TTL, own agent): returns base64 payload + bytes.",
}

# Modules by what the agent lacks elsewhere: gui for everyone,
# shell/fs only when the agent has no shell/file channel of its
# own. Core (default, compat) = gui+shell+fs. Everything else
# is advanced, one opt-in away. exec and GUI never merge
# (risk/permission differ).
MODULE_TOOLS = {
    "gui": ("observe", "act", "act_sequence", "intent",
            "wait_for", "wait_event", "screenshot"),
    "shell": ("exec",),
    "fs": ("file",),
}
CORE_TOOLS = (MODULE_TOOLS["gui"] + MODULE_TOOLS["shell"]
              + MODULE_TOOLS["fs"])
# Legacy / alias tools (0.11.30): older names that duplicate core
# verbs or the raw HTTP endpoints (act covers element click/focus
# and raw click/type/key; file covers list/read/write/stat/download;
# observe covers the element tree; snapshot covers state/windows/
# system). They stay available through the opt-in `legacy` group /
# `+legacy` module suffix so no existing agent breaks, but `all` no
# longer pays for them in every prompt prefix.
LEGACY_TOOLS = ("health", "sequence", "state", "system", "windows",
                "screen", "focus", "click", "move", "scroll", "drag",
                "type_text", "key", "files_list", "file_download",
                "file_upload", "elements", "element_click",
                "element_focus", "file_stat", "events", "adapters",
                "derived_activity", "set_intent", "text_read",
                "text_write")
ADVANCED_TOOLS = tuple(n for n in TOOL_DESCRIPTIONS
                       if n not in CORE_TOOLS and n not in LEGACY_TOOLS)
# Core budget: descriptions+names stay within budget
# (test-enforced), not a fixed tool count.
CORE_SCHEMA_BUDGET = 2000

_GROUP_HINT = ("gui|gui+shell|gui+fs|gui+shell+fs|core|advanced|"
               "legacy|all|everything (add +legacy to any module set)")


def _group_tool_names(group: str) -> tuple[str, ...] | None:
    """Tool names for a group; None = everything including legacy.
    Raises ValueError on an unknown group/module."""
    group = (group or "core").strip().lower()
    if group == "everything":
        return None
    if group == "all":
        return CORE_TOOLS + ADVANCED_TOOLS
    if group == "core":
        return CORE_TOOLS
    if group == "advanced":
        return ADVANCED_TOOLS
    if group == "legacy":
        return LEGACY_TOOLS
    modules = [m.strip() for m in group.split("+") if m.strip()]
    allowed = set(MODULE_TOOLS) | {"legacy"}
    if not modules or len(set(modules)) != len(modules) or \
            any(m not in allowed for m in modules):
        raise ValueError(
            f"unknown MCP tool group: {group!r} ({_GROUP_HINT})")
    # Stable module order regardless of spelling order, so the
    # tool list (and prompt-cache prefix) never churns.
    names: list[str] = []
    for module in ("gui", "shell", "fs", "legacy"):
        if module == "legacy":
            if "legacy" in modules:
                names.extend(LEGACY_TOOLS)
        elif module in modules:
            names.extend(MODULE_TOOLS[module])
    return tuple(names)


def select_tools(client: FastMesh1211Client,
                 group: str = "core") -> dict[str, Callable[..., Any]]:
    """Tool map for a group: gui[+shell][+fs][+legacy] modules,
    core (default = gui+shell+fs), advanced (non-legacy extras),
    all (core+advanced, canonical surface), everything (all 61
    incl. legacy), legacy (old alias names only)."""
    tools = tool_functions(client)
    names = _group_tool_names(group)
    if names is None:
        return tools
    return {k: tools[k] for k in names}


def tool_list_size(group: str = "core") -> int:
    """Bytes of name+description the group puts in an agent's
    context (schema excluded; descriptions dominate)."""
    import json as _json
    names = _group_tool_names(group)
    if names is None:
        names = tuple(TOOL_DESCRIPTIONS)
    return len(_json.dumps(
        {n: TOOL_DESCRIPTIONS[n] for n in names},
        ensure_ascii=False).encode("utf-8"))

_TAKEOVER_NOTE = (
    " USER_TAKEOVER: stop, wait_resume, re-observe (no old coords);"
    " pass expected_epoch if known.")
for _gated in ("focus", "click", "move", "scroll", "drag", "type_text", "window_action", "window_close",
               "key", "clipboard_set", "launch", "element_click",
               "element_focus", "sequence"):
    TOOL_DESCRIPTIONS[_gated] += _TAKEOVER_NOTE


def build_server(client: FastMesh1211Client | None = None,
                 group: str | None = None):
    try:
        try:
            from mcp.server.mcpserver import MCPServer as ServerClass  # mcp>=2
        except ImportError:
            from mcp.server.fastmcp import FastMCP as ServerClass  # mcp 1.x
    except ImportError as exc:  # pragma: no cover - depends on optional dep
        raise SystemExit(
            "MCP adapter needs the optional dependency: "
            'pip install "fastmesh1211[mcp]"'
        ) from exc
    client = client or make_client()
    if group is None:
        group = os.environ.get("FASTMESH1211_MCP_TOOLS", "core")
    server = ServerClass("fastmesh1211")
    for name, fn in select_tools(client, group).items():
        server.tool(name=name, description=TOOL_DESCRIPTIONS[name])(fn)
    return server


def main() -> None:
    build_server().run(transport="stdio")


if __name__ == "__main__":
    main()

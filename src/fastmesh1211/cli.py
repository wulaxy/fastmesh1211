"""Command-line interface: fastmesh1211-client <command> ..."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path

if __package__ in (None, ""):
    # Bundled AgentKit mode: cli.py + client.py live side by side;
    # run with the full path, no package install or PATH needed.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from client import FastMesh1211Client, FastMesh1211Error
else:
    from .client import FastMesh1211Client, FastMesh1211Error


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


# ------------------------------------------------------------ compact CLI
# Snapshot / observe / act / act-sequence are token-first: compact
# summaries by default, --json for one-line shaped JSON, --raw for
# the full server payload. State is one small JSON file per
# agent+session (no daemon); baseline mismatch resets server-side
# and the new snapshot_id is saved automatically.

_WRITE_ACTIONS = ("click", "type", "key", "element_click", "element_focus")
_SESSION_ENV = "FASTMESH1211_SESSION"
_STATE_DIR_ENV = "FASTMESH1211_STATE_DIR"
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_DEFAULT_RECOVERY = {
    "USER_TAKEOVER": "stop GUI input, wait for resume, then re-observe",
    "GUI_BUSY": "another agent holds the GUI lease; wait, then re-observe; do not retry-loop",
    "STALE_ELEMENT": "observe again and use a fresh element_ref; never reuse old coordinates",
    "STALE_EPOCH": "re-observe for the current epoch, then act",
    "EPOCH_MISMATCH": "re-observe for the current epoch, then act",
    "CAPABILITY_DENIED": "ask the owner to grant the capability; do not bypass",
    "AMBIGUOUS_TARGET": "observe again and refine the target; do not guess",
    "NOT_INVOKABLE": "observe again and pick another control",
    "FOCUS_REFUSED": "observe again; click the element or use keyboard navigation",
    "HWND_REUSED": "re-observe windows before acting",
    "WAIT_TIMEOUT": "re-observe current state; remaining steps were not executed",
    "VERIFY_NOT_CONFIRMED": "re-observe current state; remaining steps were not executed",
    "GUARD_NOT_MET": "re-observe current state; dependent steps were not executed",
    "BAD_INPUT": "pass valid JSON via a file path or stdin",
    "REQUEST_ID_CONFLICT": "reuse the original payload with the same request_id or start a new id",
}


class _BadInput(ValueError):
    pass


def _default_recovery(code: str | None) -> str:
    return _DEFAULT_RECOVERY.get(
        code or "", "re-observe current state, then decide; do not retry blindly")


def _clean_text(value) -> str:
    text = _URL_RE.sub("", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def format_error(code: str, recovery: str, **extra) -> str:
    data = {"code": code or "error"}
    for key, value in extra.items():
        if value not in (None, ""):
            data[key] = value
    data["recovery"] = _clean_text(recovery) or _default_recovery(code)
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _report_error(code: str, recovery: str, **extra) -> int:
    print(format_error(code, recovery, **extra), file=sys.stderr)
    return 1


def _state_dir() -> Path:
    override = os.environ.get(_STATE_DIR_ENV)
    return Path(override) if override else (Path.home() / ".fastmesh1211" / "cli")


def _session() -> str:
    return (os.environ.get(_SESSION_ENV) or "main").strip() or "main"


def _state_path(agent_id: str | None, session: str) -> Path:
    key = f"{agent_id or ''}\0{session}".encode("utf-8")
    digest = hashlib.sha1(key).hexdigest()[:20]
    return _state_dir() / f"state-{digest}.json"


def load_state(agent_id: str | None, session: str) -> dict | None:
    try:
        raw = json.loads(
            _state_path(agent_id, session).read_text(encoding="utf-8"))
    except Exception:
        return None
    if isinstance(raw, dict) and isinstance(raw.get("snapshot_id"), str) \
            and raw["snapshot_id"]:
        return raw
    return None


def _window_identity(window) -> dict | None:
    if not isinstance(window, dict):
        return None
    out = {k: window[k] for k in ("hwnd", "title", "process", "pid")
           if window.get(k) is not None}
    return out or None


def save_state(agent_id: str | None, session: str, snapshot_id: str,
               epoch, window) -> None:
    """Atomic write: temp file in the same directory, then replace."""
    path = _state_path(agent_id, session)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"snapshot_id": snapshot_id, "epoch": epoch,
               "window": _window_identity(window)}
    fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".tmp",
                               dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _brief_window(window) -> dict | None:
    if not isinstance(window, dict):
        return None
    return {"title": window.get("title") or "",
            "process": window.get("process") or ""}


def _foreground(raw: dict) -> dict | None:
    window = raw.get("foreground_window")
    if not isinstance(window, dict):
        env = raw.get("state_envelope")
        window = env.get("window") if isinstance(env, dict) else None
    return window if isinstance(window, dict) else None


def _epoch_of(raw: dict):
    control = raw.get("control")
    if isinstance(control, dict) and control.get("epoch") is not None:
        return control["epoch"]
    state = raw.get("state")
    if isinstance(state, dict):
        ctl = state.get("control")
        if isinstance(ctl, dict) and ctl.get("epoch") is not None:
            return ctl["epoch"]
    env = raw.get("state_envelope")
    if isinstance(env, dict) and env.get("epoch") is not None:
        return env["epoch"]
    return None


def _snapshot_id_of(raw: dict):
    if raw.get("snapshot_id"):
        return raw["snapshot_id"]
    env = raw.get("state_envelope")
    if isinstance(env, dict):
        return env.get("snapshot_id")
    return None


def _response_window(raw: dict):
    env = raw.get("state_envelope")
    state = raw.get("state")
    for candidate in (
            env.get("window") if isinstance(env, dict) else None,
            raw.get("foreground_window"),
            state.get("foreground_window") if isinstance(state, dict) else None):
        if isinstance(candidate, dict) and any(
                candidate.get(k) is not None for k in ("hwnd", "title", "process")):
            return candidate
    return None


def _update_state_from_response(agent_id: str | None, session: str,
                                raw: dict, fallback_window=None) -> None:
    snap_id = _snapshot_id_of(raw)
    if not snap_id:
        return
    window = _response_window(raw) or fallback_window
    try:
        save_state(agent_id, session, snap_id, _epoch_of(raw), window)
    except OSError:
        # State is an optimization only; never fail the command for it.
        pass


def compact_element(el: dict) -> dict:
    rect = el.get("rect")
    return {
        "ref": el.get("element_ref") or el.get("ref"),
        "name": el.get("name", ""),
        "role": el.get("control_type") or el.get("role") or "",
        "enabled": bool(el.get("enabled", True)),
        "rect": rect if isinstance(rect, dict) else None,
    }


def shape_snapshot(raw: dict, detail: bool = False) -> dict:
    lease = raw.get("gui_lease")
    holder = lease.get("holder_agent_id") if isinstance(lease, dict) else None
    out = {
        "version": raw.get("version"),
        "window": _brief_window(_foreground(raw)),
        "epoch": _epoch_of(raw),
        "lease_holder": holder,
        "activity": raw.get("activity"),
        "window_count": raw.get("window_count"),
    }
    if detail:
        out["capabilities"] = raw.get("capabilities")
        out["system"] = raw.get("system")
        out["exchange"] = raw.get("exchange_dir")
    return out


def shape_observe_filtered(raw: dict, limit: int = 20) -> dict:
    env = raw.get("state_envelope") or {}
    elements = env.get("elements") or []
    matched = env.get("matched")
    if matched is None:
        matched = len(elements)
    return {
        "matched": matched,
        "total": env.get("elements_total"),
        "elements": [compact_element(e) for e in elements[:limit]],
    }


def _shape_delta_env(env: dict) -> dict:
    out = {
        "diff_mode": env.get("diff_mode"),
        "total": env.get("elements_total"),
        "elements": [compact_element(e) for e in env.get("elements") or []],
    }
    if env.get("reset"):
        out["reset"] = True
    removed = env.get("removed_keys")
    if removed:
        out["removed"] = list(removed)
    return out


def shape_observe_delta(raw: dict) -> dict:
    env = raw.get("state_envelope") or {}
    delta = _shape_delta_env(env)
    out = {
        "snapshot_id": _snapshot_id_of(raw),
        "epoch": _epoch_of(raw),
        "window": _brief_window(env.get("window") or _foreground(raw)),
    }
    out.update(delta)
    return out


def _sequence_effect(raw: dict):
    results = raw.get("results") or []
    if not results:
        return raw.get("effect")
    last = results[-1] if isinstance(results[-1], dict) else {}
    if last.get("effect") is not None:
        return last["effect"]
    if "met" in last:
        return "confirmed" if last["met"] else "not_confirmed"
    return "not_requested"


def _shape_act_result(raw: dict, include_delta: bool, sequence: bool) -> dict:
    out = {
        "executed": bool(raw.get("executed", raw.get("ok", True))),
        "effect": _sequence_effect(raw) if sequence else raw.get("effect"),
        "epoch": _epoch_of(raw),
        "snapshot_id": _snapshot_id_of(raw),
    }
    if include_delta:
        env = raw.get("state_envelope")
        out["delta"] = (_shape_delta_env(env)
                        if isinstance(env, dict) and env.get("diff_mode")
                        else None)
    return out


def shape_act(raw: dict, include_delta: bool = False) -> dict:
    return _shape_act_result(raw, include_delta, sequence=False)


def shape_act_sequence(raw: dict, include_delta: bool = False) -> dict:
    return _shape_act_result(raw, include_delta, sequence=True)


def _json_compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _rect_text(rect) -> str:
    if not isinstance(rect, dict):
        return "-"
    return (f"{rect.get('x', 0)},{rect.get('y', 0)},"
            f"{rect.get('width', 0)},{rect.get('height', 0)}")


def _element_line(el: dict) -> str:
    enabled = "true" if el.get("enabled") else "false"
    return (f"  {el.get('ref')} {el.get('role') or '-'} "
            f"{_json_compact(el.get('name') or '')} "
            f"enabled={enabled} rect={_rect_text(el.get('rect'))}")


def render_text(kind: str, data: dict) -> str:
    if kind == "snapshot":
        win = data.get("window") or {}
        parts = [
            f"v={data.get('version')}",
            f"win={_json_compact(win.get('title') or '')}",
            f"proc={win.get('process') or '-'}",
            f"epoch={data.get('epoch')}",
            f"lease={data.get('lease_holder') or '-'}",
            f"activity={_json_compact(data.get('activity'))}",
            f"windows={data.get('window_count')}",
        ]
        if "capabilities" in data:
            parts.append(f"capabilities={_json_compact(data.get('capabilities'))}")
            parts.append(f"system={_json_compact(data.get('system'))}")
            parts.append(f"exchange={_json_compact(data.get('exchange'))}")
        return " ".join(parts)
    if kind == "observe-filtered":
        lines = [f"matched={data.get('matched')} total={data.get('total')}"]
        lines.extend(_element_line(e) for e in data.get("elements") or [])
        return "\n".join(lines)
    if kind == "observe":
        win = data.get("window") or {}
        head = [
            f"snap={data.get('snapshot_id')}",
            f"epoch={data.get('epoch')}",
            f"win={_json_compact(win.get('title') or '')}",
            f"proc={win.get('process') or '-'}",
            f"mode={data.get('diff_mode')}",
            f"total={data.get('total')}",
        ]
        if data.get("reset"):
            head.append("reset=true")
        lines = [" ".join(head)]
        lines.extend(_element_line(e) for e in data.get("elements") or [])
        if data.get("removed"):
            lines.append("removed=" + ",".join(map(str, data["removed"])))
        return "\n".join(lines)
    if kind in ("act", "act-sequence"):
        lines = [f"executed={'true' if data.get('executed') else 'false'} "
                 f"effect={data.get('effect')} epoch={data.get('epoch')} "
                 f"snap={data.get('snapshot_id')}"]
        delta = data.get("delta")
        if delta is not None:
            head = [f"delta={delta.get('diff_mode')} total={delta.get('total')}"]
            if delta.get("reset"):
                head.append("reset=true")
            if delta.get("removed"):
                head.append("removed=" + ",".join(map(str, delta["removed"])))
            lines.append(" ".join(head))
            lines.extend(_element_line(e) for e in delta.get("elements") or [])
        return "\n".join(lines)
    return _json_compact(data)


def _emit_output(kind: str, shaped: dict, raw: dict, args) -> int:
    if getattr(args, "raw", False):
        _print(raw)
    elif getattr(args, "json", False):
        print(_json_compact(shaped))
    else:
        print(render_text(kind, shaped))
    return 0


def _transport_error(exc: Exception) -> tuple[str, str]:
    if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
        return ("TIMEOUT",
                "request timed out; observe again once after checking the network, do not tight-loop")
    return ("UNREACHABLE",
            "service not reachable; check the private overlay and ask the owner to wake the service, no tight retry")


def _read_json_input(path: str | None):
    try:
        if path in (None, "-"):
            if sys.stdin is None or sys.stdin.isatty():
                raise ValueError("no stdin payload")
            text = sys.stdin.read()
        else:
            text = Path(path).read_text(encoding="utf-8")
        data = json.loads(text)
    except Exception as exc:
        raise _BadInput("invalid JSON input") from exc
    if not isinstance(data, (dict, list)):
        raise _BadInput("JSON input must be an object or array")
    return data


def _run_snapshot(client: FastMesh1211Client, args) -> int:
    try:
        raw = client.snapshot()
    except FastMesh1211Error as exc:
        return _report_error(
            exc.code or f"HTTP_{exc.status}",
            exc.recovery or exc.instruction or _default_recovery(exc.code))
    except (ConnectionError, TimeoutError, OSError) as exc:
        code, recovery = _transport_error(exc)
        return _report_error(code, recovery)
    shaped = shape_snapshot(raw, detail=args.detail)
    return _emit_output("snapshot", shaped, raw, args)


def _run_observe(client: FastMesh1211Client, args) -> int:
    agent_id = client.agent_id
    session = _session()
    state = (None if args.no_state
             else load_state(agent_id, session))
    keyword = args.keyword
    try:
        if keyword is not None and keyword != "":
            raw = client.observe(screenshot_tier="none",
                                 name_contains=keyword)
            shaped = shape_observe_filtered(raw, limit=20)
            return _emit_output("observe-filtered", shaped, raw, args)
        since = state.get("snapshot_id") if state else None
        raw = client.observe(screenshot_tier="none", since=since)
    except FastMesh1211Error as exc:
        return _report_error(
            exc.code or f"HTTP_{exc.status}",
            exc.recovery or exc.instruction or _default_recovery(exc.code))
    except (ConnectionError, TimeoutError, OSError) as exc:
        code, recovery = _transport_error(exc)
        return _report_error(code, recovery)
    shaped = shape_observe_delta(raw)
    if not args.no_state:
        _update_state_from_response(agent_id, session, raw,
                                    fallback_window=state.get("window")
                                    if state else None)
    return _emit_output("observe", shaped, raw, args)


def _write_failure(exc: FastMesh1211Error) -> int:
    code = exc.code or f"HTTP_{exc.status}"
    recovery = exc.recovery or exc.instruction or _default_recovery(code)
    return _report_error(code, recovery)


def _write_unknown(rid: str, task_id: str | None) -> int:
    extra = {"request_id": rid}
    if task_id:
        extra["task_id"] = task_id
    return _report_error(
        "RESULT_UNKNOWN",
        "outcome unknown: do not repost; check the actual UI/file state or the same request_id/task_id",
        **extra)


def _run_act(client: FastMesh1211Client, args) -> int:
    try:
        payload = _read_json_input(args.input)
        if not isinstance(payload, dict):
            raise _BadInput("act input must be an object")
        action = payload.get("action")
        if not isinstance(action, str) or not action.strip():
            raise _BadInput("act input needs action")
    except _BadInput:
        return _report_error("BAD_INPUT", _default_recovery("BAD_INPUT"))
    agent_id = client.agent_id
    session = _session()
    state = None if args.no_state else load_state(agent_id, session)
    params = {k: v for k, v in payload.items() if k != "action"}
    rid = params.get("request_id") or uuid.uuid4().hex
    params["request_id"] = rid
    after = params.pop("after", None)
    wait_ms = params.pop("wait_ms", 0) or 0
    if state:
        if params.get("expected_epoch") is None \
                and state.get("epoch") is not None:
            params["expected_epoch"] = state["epoch"]
        if params.get("since") is None and state.get("snapshot_id"):
            params["since"] = state["snapshot_id"]
    try:
        raw = client.act(action.strip().lower(), after=after,
                         wait_ms=wait_ms, **params)
    except FastMesh1211Error as exc:
        return _write_failure(exc)
    except Exception:
        return _write_unknown(rid, payload.get("task_id")
                              or getattr(client, "protocol_task_id", None))
    if not isinstance(raw, dict):
        return _write_unknown(rid, payload.get("task_id"))
    if raw.get("ok") is False:
        return _report_error(
            raw.get("code") or "FAILED",
            raw.get("recovery") or raw.get("instruction")
            or _default_recovery(raw.get("code")),
            request_id=raw.get("request_id") or rid)
    shaped = shape_act(raw, include_delta=args.delta)
    if not args.no_state:
        _update_state_from_response(agent_id, session, raw,
                                    fallback_window=state.get("window")
                                    if state else None)
    return _emit_output("act", shaped, raw, args)


def _run_act_sequence(client: FastMesh1211Client, args) -> int:
    try:
        payload = _read_json_input(args.input)
        if isinstance(payload, list):
            data = {"steps": payload}
        elif isinstance(payload, dict):
            data = payload
        else:
            raise _BadInput("bad sequence input")
        steps = data.get("steps")
        if not isinstance(steps, list) or not steps:
            raise _BadInput("sequence input needs steps")
        if not all(isinstance(s, dict) for s in steps):
            raise _BadInput("each step must be an object")
    except _BadInput:
        return _report_error("BAD_INPUT", _default_recovery("BAD_INPUT"))
    agent_id = client.agent_id
    session = _session()
    state = None if args.no_state else load_state(agent_id, session)
    rid = data.get("request_id") or uuid.uuid4().hex
    clean_steps = [dict(s) for s in steps]
    if state and state.get("epoch") is not None:
        for step in clean_steps:
            action = str(step.get("action") or "").strip().lower()
            if step.get("expected_epoch") is None and action in _WRITE_ACTIONS:
                step["expected_epoch"] = state["epoch"]
    since = data["since"] if "since" in data else None
    if since is None and state:
        since = state.get("snapshot_id")
    try:
        raw = client.act_sequence(
            clean_steps, depends_on_ui=data.get("depends_on_ui"),
            request_id=rid, since=since)
    except FastMesh1211Error as exc:
        return _write_failure(exc)
    except Exception:
        return _write_unknown(rid, data.get("task_id")
                              or getattr(client, "protocol_task_id", None))
    if not isinstance(raw, dict):
        return _write_unknown(rid, data.get("task_id"))
    if raw.get("ok") is False:
        return _report_error(
            raw.get("code") or "FAILED",
            raw.get("recovery") or raw.get("instruction")
            or _default_recovery(raw.get("code")),
            request_id=raw.get("request_id") or rid)
    shaped = shape_act_sequence(raw, include_delta=args.delta)
    if not args.no_state:
        _update_state_from_response(agent_id, session, raw,
                                    fallback_window=state.get("window")
                                    if state else None)
    return _emit_output("act-sequence", shaped, raw, args)


_COMPACT_COMMANDS = ("snapshot", "observe", "act", "act-sequence", "act_sequence")


def _add_output_flags(p: argparse.ArgumentParser) -> None:
    group = p.add_mutually_exclusive_group()
    group.add_argument("--raw", action="store_true",
                       help="full raw JSON from the server")
    group.add_argument("--json", action="store_true",
                       help="single-line compact JSON of the shaped result")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fastmesh1211-client", description="Control a FastMesh1211 service")
    parser.add_argument("--url", help="base URL (default: FASTMESH1211_URL or http://127.0.0.1:8001)")
    parser.add_argument("--proxy", help="proxy URL for tunnelled setups; empty string disables proxies")
    parser.add_argument("--agent-id", help="your agent id (default: FASTMESH1211_AGENT_ID); must match this device's binding")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health"); sub.add_parser("state"); sub.add_parser("windows")
    sub.add_parser("screen"); sub.add_parser("system")
    sub.add_parser("whoami"); sub.add_parser("agents")
    sub.add_parser("gui-lease"); sub.add_parser("release-gui-lease")
    p = sub.add_parser("focus"); p.add_argument("--hwnd", type=int); p.add_argument("--title"); p.add_argument("--process")
    p = sub.add_parser("click"); p.add_argument("x", type=int); p.add_argument("y", type=int)
    p.add_argument("--button", default="left"); p.add_argument("--clicks", type=int, default=1)
    p = sub.add_parser("type"); p.add_argument("text")
    p = sub.add_parser("key"); p.add_argument("keys", nargs="+")
    p = sub.add_parser("launch"); p.add_argument("program"); p.add_argument("--wait-title"); p.add_argument("--timeout", type=float, default=15)
    p = sub.add_parser("screenshot"); p.add_argument("output")
    p.add_argument("--format", default="jpeg"); p.add_argument("--quality", type=int)
    p.add_argument("--detail", choices=["standard", "high"])
    p.add_argument("--max-width", type=int); p.add_argument("--monitor", type=int, default=1)
    p = sub.add_parser("exec"); p.add_argument("program"); p.add_argument("args", nargs="*")
    p.add_argument("--stream", action="store_true", help="stream output live (NDJSON events)")
    p.add_argument("--timeout", type=int, default=300)
    p = sub.add_parser("elements")
    p.add_argument("--hwnd", type=int); p.add_argument("--title"); p.add_argument("--process")
    p.add_argument("--max-depth", type=int, default=6)
    p.add_argument("--max-elements", type=int, default=500)
    p.add_argument("--name"); p.add_argument("--automation-id"); p.add_argument("--control-type")
    for _cmd in ("element-click", "element-focus"):
        p = sub.add_parser(_cmd)
        p.add_argument("--hwnd", type=int); p.add_argument("--title"); p.add_argument("--process")
        p.add_argument("--name"); p.add_argument("--name-contains", action="store_true")
        p.add_argument("--automation-id"); p.add_argument("--control-type")
    p = sub.add_parser("upload"); p.add_argument("local"); p.add_argument("remote")
    p.add_argument("--chunk-size", type=int, default=256 * 1024)
    p = sub.add_parser("download"); p.add_argument("remote"); p.add_argument("local")
    p = sub.add_parser("stat"); p.add_argument("path"); p.add_argument("--sha256", action="store_true")

    p = sub.add_parser("snapshot", help="compact snapshot (no health chain)")
    p.add_argument("--detail", action="store_true",
                   help="include capabilities/system/exchange")
    _add_output_flags(p)

    p = sub.add_parser("observe", help="compact delta observe, or keyword filter")
    p.add_argument("keyword", nargs="?",
                   help="semantic keyword filter (name_contains)")
    p.add_argument("--no-state", action="store_true",
                   help="disable the per-agent/session delta state file")
    _add_output_flags(p)

    p = sub.add_parser("act", help="compact act; JSON from file or stdin")
    p.add_argument("input", nargs="?", default="-",
                   help="JSON file path, or - / omitted for stdin")
    p.add_argument("--delta", action="store_true",
                   help="include the post-act element delta")
    p.add_argument("--no-state", action="store_true",
                   help="disable the per-agent/session delta state file")
    _add_output_flags(p)

    p = sub.add_parser("act-sequence", aliases=["act_sequence"],
                       help="compact act sequence; JSON from file or stdin")
    p.add_argument("input", nargs="?", default="-",
                   help="JSON file path, or - / omitted for stdin")
    p.add_argument("--delta", action="store_true",
                   help="include the post-sequence element delta")
    p.add_argument("--no-state", action="store_true",
                   help="disable the per-agent/session delta state file")
    _add_output_flags(p)

    args = parser.parse_args(argv)
    compact = args.command in _COMPACT_COMMANDS
    client = FastMesh1211Client(
        args.url, proxy=args.proxy, agent_id=args.agent_id,
        retries=0 if compact else 2)
    if compact:
        try:
            if args.command == "snapshot":
                return _run_snapshot(client, args)
            if args.command == "observe":
                return _run_observe(client, args)
            if args.command == "act":
                return _run_act(client, args)
            return _run_act_sequence(client, args)
        except KeyboardInterrupt:
            return _report_error(
                "INTERRUPTED",
                "observe actual state before deciding; do not blind-retry")
        except Exception:
            # Never leak tracebacks/paths/URLs from a compact command.
            return _report_error(
                "INTERNAL_ERROR",
                "re-observe actual state, then decide; do not retry blindly")
    try:
        if args.command == "health": _print(client.health())
        elif args.command == "state": _print(client.state())
        elif args.command == "windows": _print(client.windows())
        elif args.command == "screen": _print(client.screen())
        elif args.command == "system": _print(client.system())
        elif args.command == "whoami": _print(client.agent_me())
        elif args.command == "agents": _print(client.agents())
        elif args.command == "gui-lease": _print(client.gui_lease())
        elif args.command == "release-gui-lease": _print(client.release_gui_lease())
        elif args.command == "focus":
            _print(client.focus(hwnd=args.hwnd, title_contains=args.title, process=args.process))
        elif args.command == "click": _print(client.click(args.x, args.y, args.button, args.clicks))
        elif args.command == "type": _print(client.type_text(args.text))
        elif args.command == "key": _print(client.key(*args.keys))
        elif args.command == "launch":
            _print(client.launch(args.program, wait_title_contains=args.wait_title, timeout=args.timeout))
        elif args.command == "screenshot":
            data = client.screenshot(format=args.format, detail=args.detail, quality=args.quality, max_width=args.max_width, monitor=args.monitor)
            Path(args.output).write_bytes(data)
            print(f"saved {args.output} ({len(data)} bytes)")
        elif args.command == "exec":
            if args.stream:
                exit_code = 0
                for event in client.exec_stream(args.program, args.args,
                                                timeout=args.timeout):
                    if event["type"] in ("stdout", "stderr"):
                        print(event["line"], flush=True,
                              file=sys.stderr if event["type"] == "stderr" else sys.stdout)
                    elif event["type"] == "exit":
                        exit_code = event["returncode"] or 0
                        if event.get("error"):
                            print(event["error"], file=sys.stderr)
                return exit_code
            _print(client.exec(args.program, args.args, timeout=args.timeout))
        elif args.command == "elements":
            _print(client.elements(hwnd=args.hwnd, title_contains=args.title,
                                   process=args.process, max_depth=args.max_depth,
                                   max_elements=args.max_elements, name=args.name,
                                   automation_id=args.automation_id,
                                   control_type=args.control_type))
        elif args.command in ("element-click", "element-focus"):
            criteria = {"hwnd": args.hwnd, "title_contains": args.title,
                        "process": args.process, "name": args.name,
                        "name_contains": args.name_contains,
                        "automation_id": args.automation_id,
                        "control_type": args.control_type}
            fn = client.element_click if args.command == "element-click" else client.element_focus
            _print(fn(**criteria))
        elif args.command == "upload":
            _print(client.upload_resumable(args.local, args.remote,
                                           chunk_size=args.chunk_size))
        elif args.command == "download":
            _print(client.download_resumable(args.remote, args.local))
        elif args.command == "stat":
            _print(client.file_stat(args.path, sha256=args.sha256))
    except FastMesh1211Error as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

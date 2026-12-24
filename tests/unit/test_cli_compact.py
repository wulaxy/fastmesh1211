"""Connector-style compact CLI: shaping, state file, errors, kit."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from fastmesh1211 import cli

ROOT = Path(__file__).resolve().parents[2]

WIN = {"hwnd": 123, "title": "Notepad", "process": "notepad.exe",
       "pid": 44, "rect": {"x": 0, "y": 0, "width": 800, "height": 600}}
WIN_SLIM = {"hwnd": 123, "title": "Notepad", "process": "notepad.exe",
            "pid": 44}


def _el(i, name=None, ctype="Button", enabled=True, ref=True):
    el = {"name": name or f"Item {i}", "control_type": ctype,
          "automation_id": f"a{i}",
          "rect": {"x": i, "y": i + 1, "width": 40, "height": 20}}
    if enabled is False:
        el["enabled"] = False
    if ref:
        el["element_ref"] = f"el_s1_{i}"
    return el


SNAP_RAW = {
    "ok": True,
    "version": "0.11.31",
    "server_time": 1,
    "control": {"ok": True, "state": "normal", "epoch": 7,
                "locked": False, "takeover_pause_enabled": True},
    "foreground_window": WIN,
    "windows": [WIN],
    "window_count": 4,
    "system": {"cpu_percent": 1.5, "process_count": 60},
    "events": {"recent": [], "latest_id": 0},
    "desktop_state": {"state": "normal"},
    "capabilities": {"snapshot_include": ["windows"],
                     "intent_lanes": ["L1", "L2", "L3"]},
    "agent": {"agent_id": "agent-a", "tier": "operate"},
    "gui_lease": {"holder_agent_id": "agent-b", "held_seconds": 20,
                  "holder_instance_id": "inst-1"},
    "activity": {"state": "recent", "operation_id": "op-1"},
    "exchange_dir": "exchange",
    "progress": {"running": [], "running_count": 0,
                 "recent_finished": []},
}


def _filtered_raw(count=25, total=120):
    return {
        "ok": True, "version": "0.11.31", "snapshot_id": "obs-1",
        "control": {"state": "normal", "epoch": 7},
        "foreground_window": WIN,
        "state_envelope": {
            "snapshot_id": "obs-1", "diff_mode": "filtered",
            "matched": count, "elements_total": total,
            "elements": [_el(i, "Save") for i in range(count)],
        },
    }


def _delta_raw(sid="snap-2", mode="delta", reset=False, removed=("k2",),
               elements=None):
    return {
        "ok": True, "version": "0.11.31", "snapshot_id": sid,
        "control": {"state": "normal", "epoch": 7},
        "foreground_window": WIN,
        "state_envelope": {
            "snapshot_id": sid, "window": WIN_SLIM,
            "diff_mode": mode, "reset": reset,
            "removed_keys": list(removed),
            "elements_total": 9,
            "elements": elements if elements is not None else [
                _el(0, "Save", enabled=False)],
        },
    }


ACT_RAW = {
    "executed": True, "effect": "confirmed", "x": 5, "y": 6,
    "button": "left", "clicks": 1,
    "state": {"control": {"state": "normal", "epoch": 8},
              "foreground_window": WIN, "cursor": {"x": 5, "y": 6}},
    "state_envelope": {
        "snapshot_id": "snap-2", "window": WIN_SLIM,
        "diff_mode": "delta", "reset": False, "removed_keys": ["k2"],
        "elements_total": 9,
        "elements": [_el(0, "Save", enabled=False)],
    },
    "snapshot_id": "snap-2",
}

SEQ_RAW = {
    "ok": True, "completed": 2, "stopped_at": None, "request_id": "rid",
    "results": [
        {"index": 0, "action": "element_click", "executed": True,
         "effect": "confirmed"},
        {"index": 1, "action": "verify", "executed": True, "met": True,
         "waited_ms": 12},
    ],
    "state": {"control": {"state": "normal", "epoch": 9},
              "foreground_window": WIN},
    "state_envelope": {
        "snapshot_id": "snap-3", "window": WIN_SLIM,
        "diff_mode": "delta", "reset": False, "removed_keys": [],
        "elements_total": 9, "elements": [_el(1, "Done")],
    },
    "snapshot_id": "snap-3",
}


# ------------------------------------------------------------- pure shapes
def test_shape_snapshot_fields_and_detail():
    default = cli.shape_snapshot(SNAP_RAW)
    assert list(default) == ["version", "window", "epoch", "lease_holder",
                             "activity", "window_count"]
    assert default["version"] == "0.11.31"
    assert default["window"] == {"title": "Notepad",
                                 "process": "notepad.exe"}
    assert default["epoch"] == 7
    assert default["lease_holder"] == "agent-b"
    assert default["activity"]["state"] == "recent"
    assert default["window_count"] == 4
    assert "capabilities" not in default
    assert "system" not in default
    assert "exchange" not in default

    detailed = cli.shape_snapshot(SNAP_RAW, detail=True)
    assert detailed["capabilities"] == SNAP_RAW["capabilities"]
    assert detailed["system"] == SNAP_RAW["system"]
    assert detailed["exchange"] == "exchange"

    text = cli.render_text("snapshot", default)
    assert text == ('v=0.11.31 win="Notepad" proc=notepad.exe epoch=7 '
                    'lease=agent-b activity={"state":"recent",'
                    '"operation_id":"op-1"} windows=4')
    assert "capabilities" not in text and "cpu_percent" not in text


def test_shape_observe_filtered_caps_and_candidates():
    shaped = cli.shape_observe_filtered(_filtered_raw(25, 120), limit=20)
    assert list(shaped) == ["matched", "total", "elements"]
    assert shaped["matched"] == 25
    assert shaped["total"] == 120
    assert len(shaped["elements"]) == 20
    first = shaped["elements"][0]
    assert list(first) == ["ref", "name", "role", "enabled", "rect"]
    assert first == {"ref": "el_s1_0", "name": "Save", "role": "Button",
                     "enabled": True,
                     "rect": {"x": 0, "y": 1, "width": 40, "height": 20}}


def test_shape_observe_delta_and_reset():
    shaped = cli.shape_observe_delta(_delta_raw())
    assert shaped["snapshot_id"] == "snap-2"
    assert shaped["epoch"] == 7
    assert shaped["window"] == {"title": "Notepad",
                                "process": "notepad.exe"}
    assert shaped["diff_mode"] == "delta"
    assert shaped["total"] == 9
    assert shaped["removed"] == ["k2"]
    assert "reset" not in shaped
    assert shaped["elements"][0]["enabled"] is False

    reset = cli.shape_observe_delta(_delta_raw(
        sid="snap-9", mode="full", reset=True, removed=[]))
    assert reset["diff_mode"] == "full"
    assert reset["reset"] is True
    assert "removed" not in reset

    text = cli.render_text("observe", shaped)
    assert text.splitlines()[0].startswith("snap=snap-2 epoch=7 ")
    assert "mode=delta total=9" in text
    assert "removed=k2" in text
    assert "el_s1_0 Button \"Save\" enabled=false rect=0,1,40,20" in text


def test_shape_act_and_sequence_omit_envelope_elements():
    act = cli.shape_act(ACT_RAW)
    assert list(act) == ["executed", "effect", "epoch", "snapshot_id"]
    assert act == {"executed": True, "effect": "confirmed",
                   "epoch": 8, "snapshot_id": "snap-2"}
    assert "state_envelope" not in act and "delta" not in act

    act_delta = cli.shape_act(ACT_RAW, include_delta=True)
    assert act_delta["delta"]["diff_mode"] == "delta"
    assert act_delta["delta"]["elements"][0]["ref"] == "el_s1_0"

    seq = cli.shape_act_sequence(SEQ_RAW)
    assert seq == {"executed": True, "effect": "confirmed",
                   "epoch": 9, "snapshot_id": "snap-3"}

    text = cli.render_text("act", act)
    assert text == ("executed=true effect=confirmed epoch=8 "
                    "snap=snap-2")
    text_delta = cli.render_text("act", act_delta)
    assert "delta=delta total=9" in text_delta
    assert "el_s1_0" in text_delta


def test_fixed_sample_compact_bytes_smaller_than_raw():
    cases = [
        ("snapshot", cli.shape_snapshot(SNAP_RAW), SNAP_RAW),
        ("observe", cli.shape_observe_delta(_delta_raw()), _delta_raw()),
        ("act", cli.shape_act(ACT_RAW), ACT_RAW),
    ]
    for kind, shaped, raw in cases:
        raw_bytes = len(json.dumps(raw, ensure_ascii=False,
                                   indent=2).encode("utf-8"))
        text_bytes = len(cli.render_text(kind, shaped).encode("utf-8"))
        json_bytes = len(json.dumps(shaped, ensure_ascii=False,
                                    separators=(",", ":")).encode("utf-8"))
        assert text_bytes < raw_bytes, (kind, text_bytes, raw_bytes)
        assert json_bytes < raw_bytes, (kind, json_bytes, raw_bytes)


# --------------------------------------------------------- fake HTTP server
class FakeService:
    def __init__(self):
        self.calls = []
        self.responder = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw.decode("utf-8")) if raw else None
                outer.calls.append({
                    "method": self.command, "path": self.path,
                    "body": body, "headers": dict(self.headers)})
                result = outer.responder(self.command, self.path)
                if result is None:
                    self.close_connection = True
                    return
                status, payload = result
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _handle
            do_POST = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def service(monkeypatch, tmp_path):
    svc = FakeService()
    monkeypatch.setenv("FASTMESH1211_URL", svc.url)
    monkeypatch.setenv("FASTMESH1211_AGENT_ID", "agent-a")
    monkeypatch.setenv("FASTMESH1211_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("FASTMESH1211_SESSION", "s1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                 "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    yield svc
    svc.close()


def _run(capsys, argv):
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# ------------------------------------------------------------ end-to-end CLI
def test_snapshot_cli_compact_json_raw_detail(service, capsys):
    service.responder = lambda method, path: (200, SNAP_RAW)

    code, out, err = _run(capsys, ["snapshot", "--json"])
    assert code == 0 and err == ""
    assert len(out.strip().splitlines()) == 1
    parsed = json.loads(out)
    assert parsed == cli.shape_snapshot(SNAP_RAW)
    assert len(service.calls) == 1
    assert service.calls[0]["method"] == "GET"
    assert service.calls[0]["path"].startswith("/snapshot")
    assert "/health" not in service.calls[0]["path"]

    code, out, err = _run(capsys, ["snapshot"])
    assert code == 0 and err == ""
    assert out.strip().startswith('v=0.11.31 win="Notepad"')
    assert "capabilities" not in out and "cpu_percent" not in out

    code, out, err = _run(capsys, ["snapshot", "--detail", "--json"])
    assert code == 0
    detailed = json.loads(out)
    assert set(detailed) == {"version", "window", "epoch", "lease_holder",
                             "activity", "window_count", "capabilities",
                             "system", "exchange"}
    assert detailed["exchange"] == "exchange"

    code, out, err = _run(capsys, ["snapshot", "--raw"])
    assert code == 0
    assert json.loads(out) == SNAP_RAW
    assert out == json.dumps(SNAP_RAW, ensure_ascii=False, indent=2) + "\n"


def test_existing_health_command_unchanged(service, capsys):
    service.responder = lambda method, path: (200, {"status": "ok"})
    code, out, err = _run(capsys, ["health"])
    assert code == 0
    assert out == '{\n  "status": "ok"\n}\n'


def test_observe_keyword_cli(service, capsys):
    service.responder = lambda method, path: (200, _filtered_raw(25, 120))
    code, out, err = _run(capsys, ["observe", "Save", "--json"])
    assert code == 0 and err == ""
    shaped = json.loads(out)
    assert set(shaped) == {"matched", "total", "elements"}
    assert shaped["matched"] == 25 and shaped["total"] == 120
    assert len(shaped["elements"]) == 20
    assert set(shaped["elements"][0]) == {"ref", "name", "role", "enabled",
                                         "rect"}
    path = service.calls[0]["path"]
    assert path.startswith("/observe?")
    assert "name_contains=Save" in path
    assert "screenshot_tier=none" in path
    assert "since=" not in path
    state_dir = Path(os.environ["FASTMESH1211_STATE_DIR"])
    assert not state_dir.exists() or not list(state_dir.iterdir())

    code, out, err = _run(capsys, ["observe", "Save"])
    assert code == 0
    lines = out.strip().splitlines()
    assert lines[0] == "matched=25 total=120"
    assert len(lines) == 21
    assert lines[1].startswith("  el_s1_0 Button \"Save\" enabled=true")


def test_observe_delta_state_cycle_reset_and_sessions(service, capsys, tmp_path):
    full = _delta_raw(sid="snap-1", mode="full", reset=False,
                      elements=[_el(0, "A"), _el(1, "B"), _el(2, "C")])
    delta = _delta_raw(sid="snap-2", mode="delta", removed=["old-key"],
                       elements=[_el(3, "D")])
    reset = _delta_raw(sid="snap-3", mode="full", reset=True,
                       elements=[_el(0, "A"), _el(1, "B")])
    responses = [full, delta, reset]
    seen_queries = []

    def responder(method, path):
        seen_queries.append(path)
        return 200, responses[len(seen_queries) - 1]

    service.responder = responder

    code, out, err = _run(capsys, ["observe", "--json"])
    assert code == 0, err
    assert json.loads(out)["diff_mode"] == "full"
    assert "since=" not in seen_queries[0]
    state_dir = Path(os.environ["FASTMESH1211_STATE_DIR"])
    files = list(state_dir.iterdir())
    assert len(files) == 1
    state = json.loads(files[0].read_text(encoding="utf-8"))
    assert state == {"snapshot_id": "snap-1", "epoch": 7,
                     "window": WIN_SLIM}
    assert not any(f.name.endswith(".tmp") for f in files)

    code, out, err = _run(capsys, ["observe", "--json"])
    assert code == 0, err
    assert "since=snap-1" in seen_queries[1]
    shaped = json.loads(out)
    assert shaped["diff_mode"] == "delta"
    assert shaped["removed"] == ["old-key"]
    assert shaped["elements"][0]["name"] == "D"
    state = json.loads(files[0].read_text(encoding="utf-8"))
    assert state["snapshot_id"] == "snap-2"

    # Baseline invalid server-side: reset full, state updates itself.
    code, out, err = _run(capsys, ["observe", "--json"])
    assert code == 0, err
    assert "since=snap-2" in seen_queries[2]
    shaped = json.loads(out)
    assert shaped["diff_mode"] == "full" and shaped["reset"] is True
    state = json.loads(files[0].read_text(encoding="utf-8"))
    assert state["snapshot_id"] == "snap-3"
    assert len(list(state_dir.iterdir())) == 1

    # Per-session separation: new session starts without a baseline.
    service.calls.clear()
    monkeypatch_session = os.environ["FASTMESH1211_SESSION"]
    try:
        os.environ["FASTMESH1211_SESSION"] = "s2"
        responses.append(full)
        code, out, err = _run(capsys, ["observe", "--json"])
        assert code == 0, err
        assert "since=" not in service.calls[0]["path"]
        assert len(list(state_dir.iterdir())) == 2
        # --no-state neither reads nor writes.
        before = {p.name: p.read_bytes() for p in state_dir.iterdir()}
        os.environ["FASTMESH1211_SESSION"] = "s3"
        responses.append(full)
        code, out, err = _run(capsys, ["observe", "--no-state", "--json"])
        assert code == 0, err
        assert "since=" not in service.calls[-1]["path"]
        assert {p.name: p.read_bytes()
                for p in state_dir.iterdir()} == before
        # Different agent gets a separate state file too.
        os.environ["FASTMESH1211_SESSION"] = "s1"
        os.environ["FASTMESH1211_AGENT_ID"] = "agent-b"
        responses.append(full)
        code, out, err = _run(capsys, ["observe", "--json"])
        assert code == 0, err
        assert "since=" not in service.calls[-1]["path"]
        assert len(list(state_dir.iterdir())) == 3
    finally:
        os.environ["FASTMESH1211_SESSION"] = monkeypatch_session
        os.environ["FASTMESH1211_AGENT_ID"] = "agent-a"


def test_act_cli_file_stdin_delta_state_and_no_state(service, capsys, tmp_path):
    state_dir = tmp_path / "state"
    cli.save_state("agent-a", "s1", "snap-1", 7, WIN)
    payload = tmp_path / "act.json"
    payload.write_text(json.dumps({"action": "click", "x": 5, "y": 6}),
                       encoding="utf-8")

    def responder(method, path):
        if path.startswith("/act/sequence"):
            return 200, SEQ_RAW
        return 200, ACT_RAW

    service.responder = responder

    code, out, err = _run(capsys, ["act", str(payload), "--json"])
    assert code == 0 and err == ""
    shaped = json.loads(out)
    assert shaped == {"executed": True, "effect": "confirmed",
                      "epoch": 8, "snapshot_id": "snap-2"}
    body = service.calls[0]["body"]
    assert body["action"] == "click"
    assert body["request_id"]
    assert body["expected_epoch"] == 7
    assert body["since"] == "snap-1"
    states = list(state_dir.iterdir())
    assert len(states) == 1
    state = json.loads(states[0].read_text(encoding="utf-8"))
    assert state["snapshot_id"] == "snap-2"
    assert state["epoch"] == 8
    assert state["window"]["hwnd"] == 123

    # stdin input + --delta
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(sys, "stdin", io.StringIO(
            json.dumps({"action": "type", "text": "hi"})))
        code, out, err = _run(capsys, ["act", "--json", "--delta"])
        assert code == 0, err
        shaped = json.loads(out)
        assert set(shaped) == {"executed", "effect", "epoch",
                               "snapshot_id", "delta"}
        assert shaped["delta"]["diff_mode"] == "delta"
        assert shaped["delta"]["removed"] == ["k2"]
        assert shaped["delta"]["elements"][0]["ref"] == "el_s1_0"
        assert service.calls[-1]["body"]["action"] == "type"
        assert service.calls[-1]["body"]["text"] == "hi"

        # --no-state: no baseline/epoch injection, state untouched.
        before = states[0].read_bytes()
        monkeypatch.setattr(sys, "stdin", io.StringIO(
            json.dumps({"action": "key", "keys": ["Ctrl", "S"]})))
        code, out, err = _run(capsys, ["act", "--no-state"])
        assert code == 0, err
        assert out.strip().startswith("executed=true effect=confirmed")
        body = service.calls[-1]["body"]
        assert "since" not in body and "expected_epoch" not in body
        assert body["request_id"]
        assert states[0].read_bytes() == before
    finally:
        monkeypatch.undo()


def test_act_unknown_timeout_shape_and_no_retry(service, capsys, tmp_path):
    payload = tmp_path / "act.json"
    payload.write_text(json.dumps({"action": "click", "x": 1, "y": 2}),
                       encoding="utf-8")
    service.responder = lambda method, path: None  # drop before reply

    code, out, err = _run(capsys, ["act", str(payload), "--json"])
    assert code == 1
    assert out == ""
    assert len(service.calls) == 1  # never auto-retried
    assert len(err.strip().splitlines()) == 1
    error = json.loads(err)
    assert error["code"] == "RESULT_UNKNOWN"
    assert error["request_id"] == service.calls[0]["body"]["request_id"]
    assert error["recovery"]
    assert "://" not in err and "127.0.0.1" not in err
    assert "http" not in err.lower()


def test_error_one_line_code_recovery_without_url(service, capsys):
    body = {
        "detail": {"code": "GUI_BUSY", "message": "busy"},
        "code": "GUI_BUSY",
        "message": "another agent holds the lease",
        "recovery": "wait for the holder; see http://example.invalid/x",
        "retryable": False,
    }
    service.responder = lambda method, path: (409, body)
    code, out, err = _run(capsys, ["snapshot", "--json"])
    assert code == 1 and out == ""
    assert len(err.strip().splitlines()) == 1
    error = json.loads(err)
    assert set(error) == {"code", "recovery"}
    assert error["code"] == "GUI_BUSY"
    assert "example.invalid" not in err and "://" not in err
    assert "wait for the holder" in error["recovery"]


def test_bad_input_errors_are_single_line(service, capsys, tmp_path):
    missing = tmp_path / "nope.json"
    code, out, err = _run(capsys, ["act", str(missing), "--json"])
    assert code == 1 and out == ""
    assert json.loads(err)["code"] == "BAD_INPUT"
    assert len(err.strip().splitlines()) == 1

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"x": 1}), encoding="utf-8")
    code, out, err = _run(capsys, ["act", str(bad)])
    assert code == 1 and json.loads(err)["code"] == "BAD_INPUT"

    bad.write_text(json.dumps({"steps": []}), encoding="utf-8")
    code, out, err = _run(capsys, ["act-sequence", str(bad)])
    assert code == 1 and json.loads(err)["code"] == "BAD_INPUT"
    assert service.calls == []


def test_act_sequence_cli_state_and_failure(service, capsys, tmp_path):
    cli.save_state("agent-a", "s1", "snap-1", 7, WIN)
    steps = tmp_path / "steps.json"
    steps.write_text(json.dumps([
        {"action": "element_click", "name": "Save"},
        {"action": "verify", "after": {"kind": "visible", "name": "Save"}},
    ]), encoding="utf-8")
    service.responder = lambda method, path: (200, SEQ_RAW)
    code, out, err = _run(capsys, ["act-sequence", str(steps), "--json"])
    assert code == 0 and err == ""
    shaped = json.loads(out)
    assert shaped == {"executed": True, "effect": "confirmed",
                      "epoch": 9, "snapshot_id": "snap-3"}
    assert service.calls[0]["path"] == "/act/sequence"
    body = service.calls[0]["body"]
    assert body["request_id"]
    assert body["since"] == "snap-1"
    assert body["steps"][0]["expected_epoch"] == 7
    assert "expected_epoch" not in body["steps"][1]
    state_dir = Path(os.environ["FASTMESH1211_STATE_DIR"])
    saved = json.loads(next(state_dir.iterdir()).read_text(encoding="utf-8"))
    assert saved["snapshot_id"] == "snap-3" and saved["epoch"] == 9

    # dict form via stdin + --delta
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
            {"steps": [{"action": "click", "x": 1, "y": 2}],
             "request_id": "my-rid"})))
        code, out, err = _run(capsys, ["act_sequence", "--json", "--delta"])
        assert code == 0, err
        shaped = json.loads(out)
        assert shaped["effect"] == "confirmed"
        assert shaped["delta"]["elements"][0]["ref"] == "el_s1_1"
        assert service.calls[-1]["body"]["request_id"] == "my-rid"

        # HTTP 200 but ok=false is an error line, state stays put.
        service.responder = lambda method, path: (200, {
            "ok": False, "code": "WAIT_TIMEOUT", "completed": 1,
            "stopped_at": 1, "recovery": "re-observe current state"})
        before = next(state_dir.iterdir()).read_bytes()
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
            {"steps": [{"action": "wait",
                        "condition": {"kind": "window_exists",
                                      "title": "x"}}]})))
        code, out, err = _run(capsys, ["act-sequence", "--json"])
        assert code == 1 and out == ""
        error = json.loads(err)
        assert error["code"] == "WAIT_TIMEOUT"
        assert error["recovery"] == "re-observe current state"
        assert next(state_dir.iterdir()).read_bytes() == before
    finally:
        monkeypatch.undo()


# ----------------------------------------------------------- AgentKit ${...}
def test_agentkit_kits_include_cli_and_run_by_full_path(service, tmp_path,
                                                       capsys):
    from fastmesh1211 import __version__
    out_dir = tmp_path / "kits"
    subprocess.run([sys.executable, str(ROOT / "agentkit/render.py"),
                    "--out", str(out_dir)], check=True,
                   capture_output=True)
    expected = ["FastMesh-AgentKit-GUI.zip",
                "FastMesh-AgentKit-GUI+Shell.zip",
                "FastMesh-AgentKit-GUI+FS.zip",
                "FastMesh-AgentKit-Full.zip"]
    assert sorted(p.name for p in out_dir.glob("*.zip")) == sorted(expected)
    for name in expected:
        with zipfile.ZipFile(out_dir / name) as z:
            names = z.namelist()
            manifest = json.loads(next(z.read(n) for n in names
                                       if n.endswith("manifest.json")))
            skill = next(z.read(n).decode("utf-8") for n in names
                         if n.endswith("/SKILL.md"))
        assert manifest["version"] == __version__ == "0.11.31"
        assert any(n.endswith("/cli.py") for n in names)
        assert any(n.endswith("/client.py") for n in names)
        assert "full path" in skill and "PATH" in skill
        assert "snapshot --json" in skill
        assert "MCP→HTTP" not in skill
        assert "observe=GET /observe" not in skill

    kit_dir = tmp_path / "extracted"
    with zipfile.ZipFile(out_dir / "FastMesh-AgentKit-GUI.zip") as z:
        z.extractall(kit_dir)
    folder = kit_dir / "FastMesh-AgentKit-GUI"
    cfg = tmp_path / "mcp.json"
    subprocess.run([sys.executable, str(folder / "install.py"),
                    "--config", str(cfg), "--tools", "gui"],
                   check=True, capture_output=True)
    # Direct run by full path from another cwd, no PYTHONPATH/install.
    clean_env = {k: v for k, v in os.environ.items()
                 if k not in ("PYTHONPATH", "HTTP_PROXY", "HTTPS_PROXY",
                              "ALL_PROXY", "http_proxy", "https_proxy",
                              "all_proxy")}
    clean_env.update({"NO_PROXY": "127.0.0.1,localhost",
                      "FASTMESH1211_URL": service.url,
                      "FASTMESH1211_AGENT_ID": "agent-a",
                      "FASTMESH1211_STATE_DIR": str(tmp_path / "kit-state")})
    service.responder = lambda method, path: (
        (200, SNAP_RAW) if path.startswith("/snapshot")
        else (200, _delta_raw(mode="full", removed=())))
    r = subprocess.run(
        [sys.executable, str(folder / "cli.py"), "snapshot", "--json"],
        cwd=str(tmp_path), env=clean_env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["version"] == __version__
    r2 = subprocess.run(
        [sys.executable, str(folder / "cli.py"), "observe", "--json"],
        cwd=str(tmp_path), env=clean_env, capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    assert json.loads(r2.stdout)["diff_mode"] == "full"
    assert (tmp_path / "kit-state").is_dir()

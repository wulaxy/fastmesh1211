"""Token saving: snapshot dedup + slim default, exec head/tail
truncation with full output retrievable, slim MCP descriptions."""
import sys

from fastapi.testclient import TestClient

from fastmesh1211 import snapshot as snapshot_mod
from fastmesh1211.app import create_app
from fastmesh1211.util import line_count, truncate

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))

WINS = [
    {"hwnd": 1, "title": "fg", "pid": 10, "process": "a.exe",
     "visible": True, "minimized": False, "foreground": True,
     "rect": None},
    {"hwnd": 2, "title": "bg", "pid": 11, "process": "b.exe",
     "visible": True, "minimized": False, "foreground": False,
     "rect": None},
    {"hwnd": 3, "title": "bg2", "pid": 12, "process": "c.exe",
     "visible": True, "minimized": True, "foreground": False,
     "rect": None},
]


def _patch_snapshot(monkeypatch):
    monkeypatch.setattr(snapshot_mod, "enum_windows",
                        lambda **kw: list(WINS))
    monkeypatch.setattr(snapshot_mod, "_system_summary",
                        lambda detail=False: None)
    monkeypatch.setattr(snapshot_mod, "desktop_state",
                        lambda: {"state": "normal"})
    monkeypatch.setattr(snapshot_mod, "fresh_state", lambda: {
        "foreground_window": {"hwnd": 1, "title": "fg",
                              "process": "a.exe"},
        "cursor": {"x": 0, "y": 0}})


def test_snapshot_slim_windows_default_full_on_demand(monkeypatch):
    _patch_snapshot(monkeypatch)
    body = client.get("/snapshot", headers=H).json()
    assert body["window_count"] == 3
    assert [w["hwnd"] for w in body["windows"]] == [1]  # fg only
    assert body["foreground_window"]["hwnd"] == 1
    # Envelope must not repeat top-level fields.
    env = body["state_envelope"]
    for key in ("control", "desktop_state", "gui_lease"):
        assert key not in env
        assert key in body
    for query in ("include=windows", "detail=1", "detail=full"):
        full = client.get(f"/snapshot?{query}", headers=H).json()
        assert [w["hwnd"] for w in full["windows"]] == [1, 2, 3], query
        assert full["window_count"] == 3
    # detail=high is the screenshot tier, not a windows widening.
    assert "windows" in body["capabilities"]["snapshot_include"]


def test_snapshot_elements_once_in_envelope(monkeypatch):
    _patch_snapshot(monkeypatch)
    import fastmesh1211.uia as uia
    els = [{"name": "OK", "control_type": "Button",
            "automation_id": "ok", "depth": 1}]
    monkeypatch.setattr(uia, "foreground_elements", lambda **kw: {
        "available": True, "window": WINS[0], "elements": els,
        "count": 1, "truncated": False})
    body = client.get("/snapshot?include=elements", headers=H).json()
    # Top-level elements = metadata only; list lives in envelope.
    assert body["elements"]["available"] is True
    assert body["elements"]["count"] == 1
    assert "elements" not in body["elements"]
    env_els = body["state_envelope"]["elements"]
    assert [e["name"] for e in env_els] == ["OK"]
    assert env_els[0]["element_key"]
    obs = client.get("/observe?include=windows", headers=H).json()
    assert [w["hwnd"] for w in obs["windows"]] == [1, 2, 3]
    assert "elements" not in obs["elements"]


def test_truncate_head_tail_and_lines():
    text = "".join(f"line{i}\n" for i in range(2000))
    out, truncated = truncate(text)
    assert truncated
    assert out.startswith("line0\n")
    assert out.rstrip().endswith("line1999")
    assert "line1000" not in out
    assert f"total {len(text)} chars, 2000 lines" in out
    assert len(out) < 2048 * 2 + 200
    assert truncate("short") == ("short", False)
    assert line_count("") == 0 and line_count("a") == 1
    assert line_count("a\nb\n") == 2


def test_exec_output_truncated_full_retrievable():
    code = ("for i in range(3000): print(f'out{i}')\n"
            "import sys; print('err-tail', file=sys.stderr)")
    r = client.post("/exec", headers=H, json={
        "program": sys.executable, "args": ["-c", code],
        "wait_seconds": 30})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "done"
    assert body["stdout_truncated"] is True
    assert body["stdout_lines"] == 3000
    assert body["stdout"].replace("\r\n", "\n").startswith("out0\n")
    assert body["stdout"].rstrip().endswith("out2999")
    assert "out1500" not in body["stdout"]
    assert len(body["stdout"]) < 2048 * 2 + 200
    assert "stdout_tail" not in body["progress"]  # no dup tails
    # Full text: file on disk + output endpoint agree.
    from pathlib import Path
    full_file = Path(body["stdout_file"]).read_bytes().decode("utf-8")
    assert "out1500" in full_file
    assert full_file.count("\n") == 3000
    got = client.get(f"/tasks/{body['task_id']}/output", headers=H)
    assert got.status_code == 200
    assert got.text == full_file
    err = client.get(f"/tasks/{body['task_id']}/output?stream=stderr",
                     headers=H)
    assert "err-tail" in err.text
    bad = client.get(f"/tasks/{body['task_id']}/output?stream=nope",
                     headers=H)
    assert bad.status_code == 400
    # GET /tasks/{id} is truncated the same way.
    task = client.get(f"/tasks/{body['task_id']}", headers=H).json()
    assert task["stdout_truncated"] is True
    assert task["stdout_lines"] == 3000
    assert "stdout_tail" not in task["progress"]


def test_usage_ledger_endpoint_and_event_counters():
    from fastmesh1211 import state
    r = client.post("/protocol/usage", headers=H, json={
        "input_tokens": 1200, "cached_tokens": 400,
        "output_tokens": 150, "task_id": "bench-1",
        "model": "benchmark"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert client.post("/protocol/usage", headers=H, json={
        "input_tokens": -1}).status_code == 422
    before = state.usage_stats()["totals"]
    client.get("/events", headers=H)
    client.get("/events/wait?timeout=0.05", headers=H)
    stats = client.get("/protocol/stats", headers=H).json()
    u = stats["usage_stats"]
    assert u["totals"]["input_tokens"] >= 1200
    assert u["totals"]["cached_tokens"] >= 400
    assert u["totals"]["wait_events"] == before["wait_events"] + 1
    assert u["totals"]["poll_events"] == before["poll_events"] + 1
    assert any(t["task_id"] == "bench-1" for t in u["per_task"])


def test_mcp_descriptions_slim():
    from fastmesh1211.mcp_server import (
        CORE_SCHEMA_BUDGET,
        TOOL_DESCRIPTIONS,
        tool_list_size,
    )
    assert tool_list_size("core") <= CORE_SCHEMA_BUDGET
    assert tool_list_size("core") < 1800  # was 2092; P0 adds wait_event+screenshot
    assert tool_list_size("all") < 9000   # was 16832
    # Key semantics survive the slimming.
    assert "never chain health+snapshot" in TOOL_DESCRIPTIONS["health"]
    assert "960" in TOOL_DESCRIPTIONS["screenshot"]
    assert "L3" in TOOL_DESCRIPTIONS["intent"]
    assert "mailbox" not in TOOL_DESCRIPTIONS
    assert "head+tail" in TOOL_DESCRIPTIONS["exec"]
    assert "include=windows" in TOOL_DESCRIPTIONS["snapshot"]


def test_client_observe_epoch_from_top_level():
    from fastmesh1211.client import FastMesh1211Client
    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    c.request = lambda m, p, b=None, **kw: {
        "control": {"epoch": 7},
        "state_envelope": {"snapshot_id": "s1"}}
    c.observe()
    assert c._observe_ctx == {"snapshot_id": "s1", "epoch": 7}


def test_progress_piggyback_no_history_no_tails():
    # Snapshot piggyback must not repeat finished-task output
    # tails into context on every call (2026-12-18 measurement:
    # ~4.6KB of a 7.9KB snapshot).
    from fastmesh1211.tasks import (
        TASKS, TASKS_LOCK, TaskInfo, progress_summary)
    done = TaskInfo("tok-done", "python", [], None, 300)
    done.status = "done"
    done.stdout = "x" * 2000
    run = TaskInfo("tok-run", "python", [], None, 300)
    run.status = "running"
    run.stdout = "y" * 2000
    with TASKS_LOCK:
        TASKS[done.task_id] = done
        TASKS[run.task_id] = run
    try:
        piggy = progress_summary(limit=3, include_finished=False,
                                 tails=False)
        assert piggy["recent_finished"] == []
        mine = [t for t in piggy["running"]
                if t["task_id"] == "tok-run"]
        assert mine and "stdout_tail" not in mine[0]["progress"]
        full = progress_summary(limit=10)
        fin = [t for t in full["recent_finished"]
               if t["task_id"] == "tok-done"]
        assert fin and "stdout_tail" not in fin[0]["progress"]
        run_full = [t for t in full["running"]
                    if t["task_id"] == "tok-run"]
        assert run_full[0]["progress"]["stdout_tail"].endswith("y")
    finally:
        with TASKS_LOCK:
            TASKS.pop(done.task_id, None)
            TASKS.pop(run.task_id, None)


def test_snapshot_progress_slim_default_full_on_demand(monkeypatch):
    _patch_snapshot(monkeypatch)
    body = client.get("/snapshot", headers=H).json()
    assert body["progress"]["recent_finished"] == []
    assert "progress" in body["capabilities"]["snapshot_include"]
    full = client.get("/snapshot?include=progress",
                      headers=H).json()
    assert set(full["progress"]) == {
        "running", "running_count", "recent_finished"}


def test_client_observe_auto_delta_and_filtered_baseline():
    from fastmesh1211.client import FastMesh1211Client
    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    calls = []
    replies = [
        {"control": {"epoch": 1},
         "state_envelope": {"snapshot_id": "s1",
                            "diff_mode": "full"}},
        {"control": {"epoch": 1},
         "state_envelope": {"snapshot_id": "s2",
                            "diff_mode": "delta"}},
        {"control": {"epoch": 2},
         "state_envelope": {"snapshot_id": "s3",
                            "diff_mode": "filtered"}},
        {"control": {"epoch": 2},
         "state_envelope": {"snapshot_id": "s4",
                            "diff_mode": "delta"}},
        {"control": {"epoch": 2},
         "state_envelope": {"snapshot_id": "s5",
                            "diff_mode": "full"}},
    ]

    def fake(method, path, body=None, **kw):
        calls.append(path)
        return replies.pop(0)

    c.request = fake
    c.observe()                       # no baseline yet: full
    c.observe()                       # auto since=s1
    c.observe(name_contains="OK")     # filtered: no since
    c.observe()                       # baseline kept: since=s2
    c.observe(since="")               # forced full
    assert "since=" not in calls[0]
    assert "since=s1" in calls[1]
    assert "since=" not in calls[2]
    assert "name_contains=OK" in calls[2]
    assert "since=s2" in calls[3]
    assert "since=" not in calls[4]
    assert c._observe_ctx["snapshot_id"] == "s5"


def test_snapshot_static_fields_slim(monkeypatch):
    _patch_snapshot(monkeypatch)
    monkeypatch.setattr(snapshot_mod, "desktop_state", lambda: {
        "state": "normal", "detail": "ok",
        "foreground_window": {"hwnd": 1, "title": "fg"}})
    body = client.get("/snapshot", headers=H).json()
    # No third copy of the foreground window.
    assert "foreground_window" not in body["desktop_state"]
    # Agent identity only; full record at /agents/me.
    assert set(body["agent"]) <= {
        "agent_id", "display_name", "tier", "expires_at"}
    assert "capabilities" not in body["agent"]
    # Compact capabilities: steering fields only.
    assert set(body["capabilities"]) == {
        "snapshot_include", "intent_lanes"}
    if body["activity"]:
        assert all(v not in (None, "", False, 0)
                   for v in body["activity"].values())


def test_observe_stats_ledger(monkeypatch):
    _patch_snapshot(monkeypatch)
    import fastmesh1211.uia as uia
    els = [{"name": "OK", "control_type": "Button",
            "automation_id": "ok", "depth": 1}]
    monkeypatch.setattr(uia, "foreground_elements", lambda **kw: {
        "available": True, "window": WINS[0], "elements": els,
        "count": 1, "truncated": False})
    before = client.get("/protocol/stats", headers=H).json()
    b = before["observe_stats"]["totals"]["observes"]
    client.get("/observe", headers=H)
    client.get("/observe?name_contains=OK", headers=H)
    after = client.get("/protocol/stats", headers=H).json()
    totals = after["observe_stats"]["totals"]
    assert totals["observes"] == b + 2
    assert totals["filtered"] >= 1
    assert totals["element_payload_bytes"] > 0
    assert "delta_hit_rate" in totals


def test_adaptive_delta_resyncs_when_most_changed():
    from fastmesh1211 import state
    win = {"hwnd": 9, "pid": 3, "title": "t", "process": "a.exe"}
    base = [{"name": f"n{i}", "control_type": "Button",
             "automation_id": f"a{i}", "depth": 1}
            for i in range(30)]
    state.remember_snapshot("adapt-base", win, base,
                            agent_id="x")
    changed = [dict(e, name=e["name"] + "!") for e in base]
    mode, els, removed = state.diff_elements(
        "adapt-base", win, changed, agent_id="x")
    assert mode == "full" and len(els) == 30 and removed == []
    few = [dict(e) for e in base]
    few[0] = dict(few[0], name="renamed")
    mode, els, removed = state.diff_elements(
        "adapt-base", win, few, agent_id="x")
    assert mode == "delta"

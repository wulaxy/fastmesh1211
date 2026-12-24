"""0.10.27 round-trip reduction: exec idempotency + stream resume,
snapshot, input sequence, takeover epoch, processing-time header."""
import json
import sys
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from fastmesh1211 import gui
from fastmesh1211.activity import ActivityManager, classify, manager
from fastmesh1211.app import create_app

client = TestClient(create_app(), client=("127.0.0.1", 50000))
AUTH = {"X-FastMesh-Agent-Id": "unit-test"}


@pytest.fixture(autouse=True)
def clean_manager():
    manager.reset()
    manager.set_takeover_enabled(True)
    yield
    manager.reset()
    manager.set_takeover_enabled(True)


def _rid():
    return "test-" + uuid.uuid4().hex[:12]


# ------------------------------------------------------------ idempotency

def test_exec_request_id_dedupes_and_conflicts(tmp_path):
    counter = tmp_path / "count.txt"
    code = (f"open(r'{counter}','a').write('x\\n'); print('ran')")
    payload = {"program": sys.executable, "args": ["-c", code],
               "request_id": _rid(), "wait_seconds": 30}
    first = client.post("/exec", json=payload, headers=AUTH)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["status"] == "done" and body["deduplicated"] is False
    assert "ran" in body["stdout"]  # wait_seconds: result inline

    again = client.post("/exec", json=payload, headers=AUTH)
    assert again.status_code == 200
    assert again.json()["task_id"] == body["task_id"]
    assert again.json()["deduplicated"] is True
    assert counter.read_text().count("x") == 1  # never re-executed

    conflict = dict(payload, args=["-c", "print('other')"])
    resp = client.post("/exec", json=conflict, headers=AUTH)
    assert resp.status_code == 409
    assert resp.json()["code"] == "REQUEST_ID_CONFLICT"
    assert counter.read_text().count("x") == 1


def test_exec_invalid_request_id_rejected():
    resp = client.post("/exec", headers=AUTH, json={
        "program": sys.executable, "args": ["-c", "pass"],
        "request_id": "bad id with spaces!"})
    assert resp.status_code == 400


def test_task_wait_long_poll():
    payload = {"program": sys.executable,
               "args": ["-c", "import time; time.sleep(0.5); print('late')"],
               "request_id": _rid()}
    task_id = client.post("/exec", json=payload, headers=AUTH).json()["task_id"]
    t0 = time.monotonic()
    resp = client.get(f"/tasks/{task_id}", params={"wait": 30},
                      headers=AUTH)
    assert resp.json()["status"] == "done"
    assert "late" in resp.json()["stdout"]
    assert time.monotonic() - t0 < 10


# ------------------------------------------------------------ stream resume

def test_stream_resume_after_disconnect(tmp_path):
    counter = tmp_path / "runs.txt"
    code = (
        f"open(r'{counter}','a').write('x\\n')\n"
        "import time\n"
        "for i in range(5):\n"
        "    print(f'line{i}', flush=True); time.sleep(0.25)\n")
    payload = {"program": sys.executable, "args": ["-c", code],
               "request_id": _rid(), "heartbeat_seconds": 5}
    seen = []
    with client.stream("POST", "/exec/stream", json=payload,
                       headers=AUTH) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line:
                continue
            seen.append(json.loads(line))
            if len([e for e in seen if e["type"] == "stdout"]) >= 2:
                break  # simulate tunnel drop mid-stream
    last_seq = seen[-1]["seq"]
    task_id = seen[0]["task_id"]

    # Events endpoint replays exactly what was missed.
    deadline = time.monotonic() + 15
    events = []
    while time.monotonic() < deadline:
        resp = client.get(f"/tasks/{task_id}/events",
                          params={"after_seq": last_seq, "wait": 5},
                          headers=AUTH)
        events = resp.json()["events"]
        if resp.json()["finished"]:
            break
    assert events and all(e["seq"] > last_seq for e in events)
    assert events[-1]["type"] == "exit"
    seqs = [e["seq"] for e in seen] + [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
    lines = [e["line"] for e in seen + events if e["type"] == "stdout"]
    assert lines == [f"line{i}" for i in range(5)]
    assert counter.read_text().count("x") == 1  # resumed, not re-run

    # Reattaching the stream itself with after_seq also replays.
    resp = client.post("/exec/stream",
                       json={**payload, "after_seq": last_seq},
                       headers=AUTH)
    replayed = [json.loads(ln) for ln in resp.text.splitlines() if ln]
    assert [e["seq"] for e in replayed] == [e["seq"] for e in events]
    assert resp.headers["x-fastmesh-deduplicated"] == "1"
    assert counter.read_text().count("x") == 1


def test_stream_without_request_id_still_works():
    resp = client.post("/exec/stream", headers=AUTH, json={
        "program": sys.executable, "args": ["-c", "print('hi')"]})
    events = [json.loads(ln) for ln in resp.text.splitlines() if ln]
    assert events[0]["type"] == "start" and events[-1]["type"] == "exit"
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)


# ------------------------------------------------------------ snapshot

def test_snapshot_shape_one_request():
    resp = client.get("/snapshot", headers=AUTH)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["control"]["state"] == "normal"
    assert isinstance(body["control"]["epoch"], int)
    assert "windows" in body and "window_count" in body
    assert "foreground_window" in body and "cursor" in body
    assert body["system"] is None or "cpu_percent" in body["system"]
    assert "recent" in body["events"] and "latest_id" in body["events"]
    assert "screenshot" not in body  # opt-in only
    assert resp.headers["x-fastmesh-control-epoch"] == \
        str(body["control"]["epoch"])
    assert "server-timing" in resp.headers
    assert float(resp.headers["x-fastmesh-processing-ms"]) >= 0


def test_classify_new_paths():
    spec = classify("POST", "/gui/sequence")
    assert spec.kind == "agent_takeover" and spec.gate and spec.gui_input
    assert classify("GET", "/snapshot").kind == "view"


# ------------------------------------------------------------ sequence

@pytest.fixture
def fake_input(monkeypatch):
    calls = []
    monkeypatch.setattr(gui, "_screen_size", lambda: (1920, 1080))
    monkeypatch.setattr(gui.win_input, "move_to",
                        lambda x, y: calls.append(("move", x, y)))
    monkeypatch.setattr(gui.win_input, "click",
                        lambda x, y, b, c: calls.append(("click", x, y, b, c)))
    monkeypatch.setattr(gui.win_input, "press_keys",
                        lambda keys: calls.append(("key", tuple(keys))))
    monkeypatch.setattr(gui.win_input, "cursor_pos", lambda: (10, 10))
    return calls


def test_sequence_executes_in_order(fake_input):
    resp = client.post("/gui/sequence", headers=AUTH, json={"ops": [
        {"op": "move", "x": 100, "y": 200},
        {"op": "wait", "seconds": 0.01},
        {"op": "click", "x": 100, "y": 200},
        {"op": "key", "keys": ["enter"]},
    ]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["completed"] == 4
    assert [r["op"] for r in body["results"]] == \
        ["move", "wait", "click", "key"]
    assert fake_input == [("move", 100, 200),
                          ("click", 100, 200, "left", 1),
                          ("key", ("enter",))]
    assert body["state"]["control"]["epoch"] == manager.epoch


def test_sequence_invalid_op_nothing_executes(fake_input):
    resp = client.post("/gui/sequence", headers=AUTH, json={"ops": [
        {"op": "move", "x": 100, "y": 200},
        {"op": "click", "x": 99999, "y": 200},
    ]})
    assert resp.status_code == 400
    assert "index 1" in resp.json()["detail"]
    assert fake_input == []  # validated upfront, no partial run

    resp = client.post("/gui/sequence", headers=AUTH, json={"ops": [
        {"op": "key", "keys": ["no-such-key-xyz"]}]})
    assert resp.status_code == 400 and fake_input == []


def test_sequence_takeover_aborts_remaining(fake_input, monkeypatch):
    checks = {"n": 0}

    def locked():
        checks["n"] += 1
        # gate dependency + op0 check pass; takeover before op1.
        return checks["n"] > 2

    monkeypatch.setattr(manager, "is_locked", locked)
    resp = client.post("/gui/sequence", headers=AUTH, json={"ops": [
        {"op": "move", "x": 1, "y": 1},
        {"op": "click", "x": 1, "y": 1},
        {"op": "key", "keys": ["enter"]},
    ]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False and body["code"] == "USER_TAKEOVER"
    assert body["stopped_at"] == 1 and body["completed"] == 1
    assert len(body["results"]) == 1
    assert fake_input == [("move", 1, 1)]  # click/key never ran


# ------------------------------------------------------------ epoch

def test_epoch_increments_on_takeover_and_resume():
    mgr = ActivityManager(resume_grace=0.5)
    assert mgr.epoch == 0
    op = mgr.begin_request("POST", "/gui/click")
    assert mgr.note_physical_input("click", now=mgr._clock()) is True
    assert mgr.epoch == 1 and mgr.is_locked()
    assert mgr.control_state()["epoch"] == 1
    assert mgr.request_resume() is True
    mgr.tick(now=mgr._clock() + 10)
    assert mgr.state_name == "normal"
    assert mgr.epoch == 2
    mgr.finish(op, 200)


def test_stale_epoch_rejected_body_and_header(fake_input):
    resp = client.post("/gui/move", headers=AUTH,
                       json={"x": 1, "y": 1, "expected_epoch": 999})
    assert resp.status_code == 409
    assert resp.json()["code"] == "STALE_EPOCH"
    assert resp.json()["epoch"] == manager.epoch

    resp = client.post("/gui/click", json={"x": 1, "y": 1}, headers={
        **AUTH, "X-FastMesh-Expected-Epoch": "999"})
    assert resp.status_code == 409
    assert resp.json()["code"] == "STALE_EPOCH"

    # Current epoch passes the gate; no epoch also still works.
    resp = client.post("/gui/move", headers=AUTH, json={
        "x": 1, "y": 1, "expected_epoch": manager.epoch})
    assert resp.status_code == 200 and "state" in resp.json()
    resp = client.post("/gui/move", headers=AUTH, json={"x": 2, "y": 2})
    assert resp.status_code == 200


def test_locked_wins_over_stale_epoch_and_423_has_epoch(fake_input):
    op = manager.begin_request("POST", "/gui/click")
    assert manager.note_physical_input("click") is True
    resp = client.post("/gui/move", headers=AUTH,
                       json={"x": 1, "y": 1, "expected_epoch": 999})
    assert resp.status_code == 423
    assert resp.json()["code"] == "USER_TAKEOVER"
    assert resp.json()["epoch"] == manager.epoch == 1
    state = client.get("/gui/control-state", headers=AUTH).json()
    assert state["epoch"] == 1 and state["locked"] is True
    manager.finish(op, 423)


def test_prune_evicts_task_disk_artifacts(tmp_path, monkeypatch):
    from fastmesh1211 import tasks
    from fastmesh1211.core import settings
    monkeypatch.setattr(settings, "tasks_dir", tmp_path)
    monkeypatch.setattr(tasks, "MAX_TASKS_IN_MEMORY", 1)
    old_tasks, old_req = dict(tasks.TASKS), dict(tasks.REQUEST_INDEX)
    tasks.TASKS.clear()
    tasks.REQUEST_INDEX.clear()
    try:
        for i, tid in enumerate(("old1", "old2", "new3")):
            t = tasks.TaskInfo(tid, "p", [], None, 1,
                               request_id=f"r{i}")
            t.status = "done"
            t.created_at = i
            tasks.TASKS[tid] = t
            tasks.REQUEST_INDEX[f"r{i}"] = tid
            for suffix in (".json", ".events.jsonl", ".stdout.txt",
                           ".stderr.txt"):
                (tmp_path / f"{tid}{suffix}").write_text("x",
                                                         encoding="utf-8")
        with tasks.TASKS_LOCK:
            tasks._prune_tasks_locked()
        assert set(tasks.TASKS) == {"new3"}
        assert "r0" not in tasks.REQUEST_INDEX
        assert not any(tmp_path.glob("old1*"))
        assert not any(tmp_path.glob("old2*"))
        assert (tmp_path / "new3.json").is_file()
    finally:
        tasks.TASKS.clear()
        tasks.TASKS.update(old_tasks)
        tasks.REQUEST_INDEX.clear()
        tasks.REQUEST_INDEX.update(old_req)


def test_task_event_log_byte_cap(tmp_path, monkeypatch):
    from fastmesh1211 import tasks
    from fastmesh1211.core import settings
    monkeypatch.setattr(settings, "tasks_dir", tmp_path)
    monkeypatch.setattr(tasks, "MAX_EVENT_BYTES_PER_TASK", 300)
    t = tasks.TaskInfo("capped", "p", [], None, 1)
    for i in range(30):
        t.record_event("stdout", text=f"line-{i}-" + "x" * 20)
    path = tmp_path / "capped.events.jsonl"
    assert path.stat().st_size <= 300
    assert t.events[-1]["text"].startswith("line-29")

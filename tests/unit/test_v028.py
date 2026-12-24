"""0.10.28: NODELAY protocol, snapshot include, GUI lifecycle
(serial + sequence/launch idempotency + unknown), MCP core grouping,
condition wait, redundancy removals, event cursor."""
import json
import socket
import threading
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fastmesh1211 import gui, lifecycle, mcp_server, snapshot, waitcond
from fastmesh1211.app import create_app
from fastmesh1211.events import EventBus

client = TestClient(create_app(), client=("127.0.0.1", 50000))
AUTH = {"X-FastMesh-Agent-Id": "unit-test"}


# --------------------------------------------------------------- O1
def test_nodelay_protocol_sets_socket_option():
    from fastmesh1211.service import _nodelay_http_protocol

    proto_cls = _nodelay_http_protocol()
    calls = []

    class FakeSock:
        def setsockopt(self, *args):
            calls.append(args)

    class FakeTransport:
        def get_extra_info(self, name):
            return FakeSock() if name == "socket" else None

    proto = proto_cls.__new__(proto_cls)
    proto.connections = set()
    # connection_made also reads local/remote addr; stub those parts
    # by checking only that NODELAY was requested before any failure
    # from the fake transport's missing address info.
    try:
        proto.connection_made(FakeTransport())
    except Exception:
        pass
    assert (socket.IPPROTO_TCP, socket.TCP_NODELAY, 1) in calls


# --------------------------------------------------------------- O2
def test_snapshot_include_parse():
    assert snapshot._parse_include(None, False) == set()
    assert snapshot._parse_include("elements,screenshot", False) == {
        "elements", "screenshot"}
    assert snapshot._parse_include("elements", True) == {
        "elements", "screenshot"}
    with pytest.raises(HTTPException) as exc:
        snapshot._parse_include("bogus", False)
    assert exc.value.status_code == 400


def test_snapshot_capabilities_and_desktop_state(monkeypatch):
    monkeypatch.setattr(gui, "desktop_state",
                        lambda: {"state": "normal"})
    monkeypatch.setattr(snapshot, "desktop_state",
                        lambda: {"state": "normal"})
    monkeypatch.setattr(snapshot, "enum_windows", lambda **kw: [])
    monkeypatch.setattr(snapshot, "_system_summary",
                        lambda detail=False: None)
    monkeypatch.setattr(snapshot, "_monitors", lambda: [])
    resp = client.get("/snapshot?events=0", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["desktop_state"] == {"state": "normal"}
    # 0.10.39: compact capabilities by default; full flag dict
    # via include=capabilities.
    assert "operation_first" not in body["capabilities"]
    assert "condition_wait" not in body["capabilities"]
    assert "monitors" not in body
    assert "mailbox_unread" not in body
    assert "elements" not in body  # lean by default
    full = client.get(
        "/snapshot?events=0&include=capabilities,monitors",
        headers=AUTH).json()
    assert full["capabilities"]["condition_wait"] is True
    assert full["monitors"] == []


def test_snapshot_include_elements(monkeypatch):
    monkeypatch.setattr(snapshot, "desktop_state",
                        lambda: {"state": "normal"})
    monkeypatch.setattr(snapshot, "enum_windows", lambda **kw: [])
    monkeypatch.setattr(snapshot, "_system_summary",
                        lambda detail=False: None)
    monkeypatch.setattr(snapshot, "_monitors", lambda: [])
    import fastmesh1211.uia as uia
    monkeypatch.setattr(uia, "foreground_elements",
                        lambda **kw: {"available": True, "elements": [],
                                      "count": 0, "truncated": False})
    resp = client.get("/snapshot?events=0&include=elements",
                      headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["elements"]["available"] is True
    bad = client.get("/snapshot?include=nope", headers=AUTH)
    assert bad.status_code == 400


# --------------------------------------------------------------- O5
def test_registry_dedupe_conflict_unknown(tmp_path):
    reg = lifecycle.GuiOpRegistry(data_dir=tmp_path)
    record, created = reg.begin("sequence", "op-1", {"ops": []})
    assert created and record["status"] == "running"
    again, created = reg.begin("sequence", "op-1", {"ops": []})
    assert not created and again["op_id"] == record["op_id"]
    with pytest.raises(HTTPException) as exc:
        reg.begin("sequence", "op-1", {"ops": [{"op": "wait"}]})
    assert exc.value.status_code == 409
    # Simulate service death mid-op: fresh registry over same dir
    # must report unknown, never success.
    reg2 = lifecycle.GuiOpRegistry(data_dir=tmp_path)
    record2, created2 = reg2.begin("sequence", "op-1", {"ops": []})
    assert not created2 and record2["status"] == "unknown"
    out = lifecycle.deduped_response(record2)
    assert out["ok"] is False and "instruction" in out
    reg.finish("op-1", "done", result={"completed": 0})
    record3, _ = reg.begin("sequence", "op-1", {"ops": []})
    assert record3["status"] == "done"


def test_gui_serial_blocks_concurrent(monkeypatch):
    monkeypatch.setattr(lifecycle, "GUI_QUEUE_WAIT", 0.2)
    entered = threading.Event()
    release = threading.Event()

    def holder():
        gen = lifecycle.gui_serial()
        next(gen)
        entered.set()
        release.wait(5)
        with pytest.raises(StopIteration):
            next(gen)

    thread = threading.Thread(target=holder)
    thread.start()
    assert entered.wait(5)
    gen = lifecycle.gui_serial()
    with pytest.raises(HTTPException) as exc:
        next(gen)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "GUI_BUSY"
    release.set()
    thread.join(5)


def test_sequence_request_id_dedupe(monkeypatch, tmp_path):
    reg = lifecycle.GuiOpRegistry(data_dir=tmp_path)
    monkeypatch.setattr(gui, "gui_ops", reg)
    monkeypatch.setattr(gui, "_screen_size", lambda: (1920, 1080))
    monkeypatch.setattr(gui.win_input, "release_modifiers", lambda: None)
    body = {"ops": [{"op": "wait", "seconds": 0}],
            "request_id": "seq-test-1"}
    first = client.post("/gui/sequence", json=body, headers=AUTH)
    assert first.status_code == 200 and first.json()["ok"] is True
    assert first.json()["deduplicated"] is False
    second = client.post("/gui/sequence", json=body, headers=AUTH)
    assert second.json()["deduplicated"] is True
    assert second.json()["status"] == "done"
    conflict = client.post(
        "/gui/sequence",
        json={"ops": [{"op": "wait", "seconds": 0.1}],
              "request_id": "seq-test-1"}, headers=AUTH)
    assert conflict.status_code == 409


def test_launch_request_id_dedupe(monkeypatch, tmp_path):
    reg = lifecycle.GuiOpRegistry(data_dir=tmp_path)
    monkeypatch.setattr(gui, "gui_ops", reg)
    calls = []
    monkeypatch.setattr(gui, "_gui_launch",
                        lambda req: calls.append(req.program) or
                        {"pid": 42, "found": False, "window": None,
                         "waited_ms": 1})
    body = {"program": "notepad.exe", "request_id": "launch-1"}
    first = client.post("/gui/launch", json=body, headers=AUTH)
    second = client.post("/gui/launch", json=body, headers=AUTH)
    assert first.json()["pid"] == 42
    assert second.json()["deduplicated"] is True
    assert calls == ["notepad.exe"]  # launched exactly once


# --------------------------------------------------------------- R4
def test_mcp_core_grouping():
    class FakeClient:
        def __getattr__(self, name):
            return lambda *a, **kw: {}

    core = mcp_server.select_tools(FakeClient(), "core")
    assert set(core) == set(mcp_server.CORE_TOOLS)
    assert mcp_server.tool_list_size("core") <= mcp_server.CORE_SCHEMA_BUDGET
    # 0.10.45: act verb subsumes click/type/key in core.
    for name in ("observe", "act", "act_sequence", "exec",
                 "file"):
        assert name in core
    advanced = mcp_server.select_tools(FakeClient(), "advanced")
    # 0.11.30: advanced = canonical extras; legacy aliases moved out.
    assert "task" in advanced and "adapters" not in advanced
    assert "observe" not in advanced
    assert "adapters" in mcp_server.select_tools(FakeClient(), "legacy")
    all_tools = mcp_server.select_tools(FakeClient(), "all")
    assert len(all_tools) == len(core) + len(advanced)
    # Advanced truly absent from the default list = real token saving.
    assert mcp_server.tool_list_size("core") < \
        mcp_server.tool_list_size("all") * 0.6
    with pytest.raises(ValueError):
        mcp_server.select_tools(FakeClient(), "bogus")


# --------------------------------------------------------------- O3
def test_wait_window_hit_and_timeout(monkeypatch):
    win = {"hwnd": 1, "title": "Hello World", "process": "app.exe"}
    monkeypatch.setattr(waitcond, "enum_windows",
                        lambda **kw: [win])
    hit = waitcond.wait_for(
        {"kind": "window_exists", "title_contains": "hello"}, 1)
    assert hit["met"] is True and hit["window"] == win
    gone = waitcond.wait_for(
        {"kind": "window_gone", "title_contains": "nope"}, 1)
    assert gone["met"] is True
    t0 = time.monotonic()
    miss = waitcond.wait_for(
        {"kind": "window_exists", "title_contains": "nope"}, 0.3)
    assert miss["timed_out"] is True
    assert time.monotonic() - t0 >= 0.3


def test_wait_control_state_and_bad_condition():
    hit = waitcond.wait_for(
        {"kind": "control_state", "state": "normal"}, 1)
    assert hit["met"] is True
    with pytest.raises(HTTPException):
        waitcond.wait_for({"kind": "bogus"}, 0)
    resp = client.post("/wait", json={
        "condition": {"kind": "control_state", "state": "normal"},
        "timeout": 1}, headers=AUTH)
    assert resp.status_code == 200 and resp.json()["met"] is True


def test_wait_event(monkeypatch, tmp_path):
    bus = EventBus(data_dir=tmp_path)
    monkeypatch.setattr(waitcond, "bus", bus)
    threading.Timer(0.2, lambda: bus.ingest(
        {"source": "trae-cn", "type": "trae.task_stop"})).start()
    hit = waitcond.wait_for(
        {"kind": "event", "source": "trae-cn",
         "type": "trae.task_stop"}, 5)
    assert hit["met"] is True and len(hit["events"]) == 1


# ------------------------------------------------------- redundancy
def test_removed_endpoints_gone():
    assert client.get("/gui/state", headers=AUTH).status_code == 404
    assert client.post("/files/upload?path=x", content=b"hi",
                       headers=AUTH).status_code == 404


def test_event_cursor_invalidation(tmp_path):
    bus = EventBus(data_dir=tmp_path, max_events=3)
    for _ in range(5):
        bus.ingest({"source": "s", "type": "t"})
    state = bus.cursor_state(1)  # evicted already
    assert state["cursor_invalid"] is True
    assert bus.cursor_state(4)["cursor_invalid"] is False
    assert bus.cursor_state(999)["cursor_invalid"] is True
    assert bus.cursor_state(0)["cursor_invalid"] is False
    resp = client.get("/events?since=999999", headers=AUTH)
    assert resp.json()["cursor_invalid"] is True


def test_registry_persistence_shape(tmp_path):
    reg = lifecycle.GuiOpRegistry(data_dir=tmp_path)
    reg.begin("launch", "l-1", {"program": "x"})
    reg.finish("l-1", "done", result={"pid": 1})
    raw = json.loads((tmp_path / "gui-ops.json").read_text())
    assert raw["l-1"]["status"] == "done"

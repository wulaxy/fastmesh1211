"""v0.8.0: UIA elements, streaming exec, resumable transfer."""
import hashlib
import json
import sys

from fastapi.testclient import TestClient

from fastmesh1211.app import create_app
from fastmesh1211.uia import element_info, matches, walk_elements

client = TestClient(create_app(), client=("127.0.0.1", 50000))
AUTH = {"X-FastMesh-Agent-Id": "unit-test"}


# --------------------------------------------------------------- UIA logic

class FakeRect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top = left, top
        self.right, self.bottom = right, bottom


class FakeControl:
    def __init__(self, name, control_type="Button", automation_id="",
                 children=None, rect=(0, 0, 100, 40)):
        self.Name = name
        self.ControlTypeName = control_type
        self.AutomationId = automation_id
        self.ClassName = "Fake"
        self.BoundingRectangle = FakeRect(*rect)
        self.IsEnabled = True
        self.IsOffscreen = False
        self.HasKeyboardFocus = False
        self._children = children or []

    def GetChildren(self):
        return self._children

    def GetValuePattern(self):
        return None


def test_walk_elements_depth_and_limit():
    tree = FakeControl("root", "Window", children=[
        FakeControl("OK", automation_id="okBtn"),
        FakeControl("panel", "Pane", children=[FakeControl("deep")]),
    ])
    pairs, truncated = walk_elements(tree, max_depth=6, max_elements=100)
    assert [i["name"] for i, _ in pairs] == ["root", "OK", "panel", "deep"]
    assert not truncated
    pairs, truncated = walk_elements(tree, max_depth=0, max_elements=100)
    assert [i["name"] for i, _ in pairs] == ["root"]
    pairs, truncated = walk_elements(tree, max_depth=6, max_elements=2)
    assert len(pairs) == 2 and truncated


def test_element_info_and_matches():
    info = element_info(FakeControl("Save", automation_id="saveBtn"), 1,
                        include_value=True)
    assert info["rect"] == {"x": 0, "y": 0, "width": 100, "height": 40}
    assert info["value"] is None
    assert matches(info, name="Save", name_contains=False,
                   automation_id=None, control_type="button")
    assert matches(info, name="sav", name_contains=True,
                   automation_id="saveBtn", control_type=None)
    assert not matches(info, name="sav", name_contains=False,
                       automation_id=None, control_type=None)
    assert not matches(info, name=None, name_contains=False,
                       automation_id="other", control_type=None)


def test_elements_endpoint_platform_guard():
    resp = client.get("/gui/elements", params={"hwnd": 1}, headers=AUTH)
    if sys.platform != "win32":
        assert resp.status_code == 501
    stranger = TestClient(create_app(),
                          client=("100.99.9.9", 50000))
    assert stranger.get("/gui/elements").status_code in (401, 403)


# --------------------------------------------------------------- streaming

def _stream(payload):
    resp = client.post("/exec/stream", json=payload, headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in resp.text.splitlines() if line]


def test_exec_stream_lines_and_exit():
    code = ("import sys; print('one'); print('two', file=sys.stderr);"
            " print('three')")
    events = _stream({"program": sys.executable, "args": ["-c", code]})
    types = [e["type"] for e in events]
    assert types[0] == "start" and types[-1] == "exit"
    assert [e["line"] for e in events if e["type"] == "stdout"] == \
        ["one", "three"]
    assert [e["line"] for e in events if e["type"] == "stderr"] == ["two"]
    assert events[-1]["returncode"] == 0
    assert events[-1]["status"] == "done"
    # Persisted like a normal task.
    task = client.get(f"/tasks/{events[0]['task_id']}", headers=AUTH)
    assert task.json()["status"] == "done"
    assert "one" in task.json()["stdout"]


def test_exec_stream_heartbeat_and_timeout():
    code = "import time; print('go', flush=True); time.sleep(30)"
    events = _stream({"program": sys.executable, "args": ["-c", code],
                      "timeout": 3, "heartbeat_seconds": 1})
    assert any(e["type"] == "heartbeat" for e in events)
    assert events[-1]["status"] == "failed"
    assert "timeout" in events[-1]["error"]


def test_exec_stream_missing_program_and_detached_rejected():
    events = _stream({"program": "no-such-program-fastmesh"})
    assert events[-1]["status"] == "failed"
    resp = client.post("/exec/stream",
                       json={"program": "x", "detached": True}, headers=AUTH)
    assert resp.status_code == 400


# --------------------------------------------------------------- resumable

def _init(path, data, chunk_size=16 * 1024):
    return client.post("/files/upload-session/init", json={
        "path": str(path), "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "chunk_size": chunk_size}, headers=AUTH)


def test_resumable_upload_resume_and_complete(tmp_path):
    data = bytes(range(256)) * 200  # 51200 bytes -> 4 chunks of 16K
    dest = tmp_path / "big.bin"
    session = _init(dest, data).json()
    assert session["total_chunks"] == 4
    assert session["received_chunks"] == []
    sid = session["session_id"]
    chunk = data[:16 * 1024]
    resp = client.post(f"/files/upload-session/{sid}/chunks/0",
                       content=chunk, headers={
                           **AUTH,
                           "X-Chunk-Sha256": hashlib.sha256(chunk).hexdigest()})
    assert resp.json()["received_chunks"] == [0]
    # Incomplete complete -> 409 with missing list.
    resp = client.post(f"/files/upload-session/{sid}/complete",
                       json={}, headers=AUTH)
    assert resp.status_code == 409
    assert resp.json()["detail"]["missing_chunks"] == [1, 2, 3]
    # Re-init with same identity resumes the same session.
    again = _init(dest, data).json()
    assert again["session_id"] == sid
    assert again["received_chunks"] == [0]
    # Wrong-size and bad-hash chunks rejected.
    assert client.post(f"/files/upload-session/{sid}/chunks/1",
                       content=b"short", headers=AUTH).status_code == 400
    chunk1 = data[16 * 1024:32 * 1024]
    assert client.post(f"/files/upload-session/{sid}/chunks/1",
                       content=chunk1,
                       headers={**AUTH, "X-Chunk-Sha256": "0" * 64}
                       ).status_code == 400
    for index in (1, 2, 3):
        part = data[index * 16 * 1024:(index + 1) * 16 * 1024]
        resp = client.post(f"/files/upload-session/{sid}/chunks/{index}",
                           content=part, headers=AUTH)
        assert resp.status_code == 200
    done = client.post(f"/files/upload-session/{sid}/complete",
                       json={}, headers=AUTH)
    assert done.status_code == 200
    assert done.json()["sha256"] == hashlib.sha256(data).hexdigest()
    assert dest.read_bytes() == data
    # Session cleaned up.
    assert client.get(f"/files/upload-session/{sid}",
                      headers=AUTH).status_code == 404


def test_resumable_upload_empty_file(tmp_path):
    dest = tmp_path / "empty.bin"
    session = _init(dest, b"").json()
    assert session["total_chunks"] == 0 and session["complete"]
    done = client.post(
        f"/files/upload-session/{session['session_id']}/complete",
        json={}, headers=AUTH)
    assert done.status_code == 200 and dest.read_bytes() == b""


def test_download_range_and_stat(tmp_path):
    target = tmp_path / "data.txt"
    target.write_bytes(b"0123456789abcdef")
    resp = client.get("/files/download", params={"path": str(target)},
                      headers={**AUTH, "Range": "bytes=4-9"})
    assert resp.status_code == 206
    assert resp.content == b"456789"
    assert resp.headers["content-range"] == "bytes 4-9/16"
    resp = client.get("/files/download", params={"path": str(target)},
                      headers={**AUTH, "Range": "bytes=10-"})
    assert resp.content == b"abcdef"
    resp = client.get("/files/download", params={"path": str(target)},
                      headers={**AUTH, "Range": "bytes=-4"})
    assert resp.content == b"cdef"
    resp = client.get("/files/download", params={"path": str(target)},
                      headers={**AUTH, "Range": "bytes=99-"})
    assert resp.status_code == 416
    stat = client.get("/files/stat",
                      params={"path": str(target), "sha256": 1}, headers=AUTH)
    assert stat.json()["size"] == 16
    assert stat.json()["sha256"] == hashlib.sha256(
        b"0123456789abcdef").hexdigest()

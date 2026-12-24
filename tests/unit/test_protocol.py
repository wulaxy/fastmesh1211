"""0.10.29 batch1: Task/Execution/Evidence protocol + timeline."""
import os
import sys
import time

from fastapi.testclient import TestClient

from fastmesh1211.app import create_app
from fastmesh1211.protocol import ProtocolStore, store

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))


def test_task_lifecycle_and_timeline():
    r = client.post("/protocol/tasks", json={"title": "测试任务"},
                    headers=H)
    assert r.status_code == 200
    tid = r.json()["task"]["id"]
    r = client.post("/exec", json={"program": sys.executable,
                                   "args": ["-c", "pass"],
                                   "wait_seconds": 5},
                    headers={**H, "X-FastMesh-Task": tid})
    assert r.status_code == 200
    assert r.json()["protocol_task_id"] == tid
    task = client.get(f"/protocol/tasks/{tid}", headers=H).json()["task"]
    assert task["execution_count"] >= 1
    assert task["executions"][-1]["kind"] == "exec"
    # Default verify template (0.10.38): exit code confirmed.
    assert task["executions"][-1]["evidence"]["effect_status"] == \
        "confirmed"
    assert task["executions"][-1]["evidence"]["template"] == \
        "exec_exit_code"
    r = client.post(f"/protocol/tasks/{tid}/complete", headers=H)
    assert r.json()["task"]["status"] == "completed"
    tl = client.get("/timeline", headers=H).json()["executions"]
    assert any(e["task_id"] == tid for e in tl)


def test_taskless_write_creates_operation_not_task():
    """0.10.38: no auto temp Task; a first-class Operation."""
    before = len(store.list_tasks(200))
    r = client.post("/exec", json={"program": sys.executable,
                                   "args": ["-c", "pass"],
                                   "wait_seconds": 5}, headers=H)
    assert r.status_code == 200
    assert r.json()["protocol_task_id"] is None
    assert len(store.list_tasks(200)) == before
    op = client.get(
        f"/protocol/operations/{r.json()['operation_id']}",
        headers=H).json()["operation"]
    assert op["task_id"] is None
    assert op["status"] == "done"
    assert op["verification_category"] == "success"
    assert op["session_id"]


def test_stale_and_restart_honesty(tmp_path):
    s = ProtocolStore(data_dir=tmp_path, stale_seconds=0.01)
    t = s.create_task("会过期")
    time.sleep(0.02)
    assert s.get_task(t["id"])["status"] == "stale"
    s2 = ProtocolStore(data_dir=tmp_path, stale_seconds=9999)
    t2 = s2.create_task("重启")
    s2.record_execution(t2["id"], kind="gui", summary="click",
                        outcome="running")
    s3 = ProtocolStore(data_dir=tmp_path, stale_seconds=9999)
    got = s3.get_task(t2["id"])
    # Running-at-restart becomes unknown (ordinary log); the task
    # is stale, never blocked or auto-completed.
    assert got["status"] == "stale"
    assert got["executions"][-1]["outcome"] == "unknown"
    assert "pending_reconciliation" not in got
    assert "reconciliation" not in got["executions"][-1]


def test_file_stamp_and_atomic_tmp_cross_process(tmp_path):
    from fastmesh1211.core import atomic_tmp, file_stamp
    path = tmp_path / "state.json"
    path.write_text('{"a":1}', encoding="utf-8")
    # Same second, same byte length, different content: nanosecond
    # mtime still changes, so (mtime_ns, size) detects it.
    fixed = float(int(time.time()))
    os.utime(path, (fixed, fixed))
    first = file_stamp(path)
    path.write_text('{"a":2}', encoding="utf-8")
    assert file_stamp(path) != first
    assert atomic_tmp(path) != atomic_tmp(path)
    assert "tmp" in atomic_tmp(path).name


def test_protocol_reloads_same_second_external_write(tmp_path):
    s1 = ProtocolStore(data_dir=tmp_path, restart_honesty=False)
    s2 = ProtocolStore(data_dir=tmp_path, restart_honesty=False)
    t1 = s1.create_task("一")
    fixed = float(int(time.time()))
    os.utime(tmp_path / "protocol.json", (fixed, fixed))
    assert s2.get_task(t1["id"])["title"] == "一"
    t2 = s1.create_task("二")
    # Second-level mtime would miss this update; (ns, size) does not.
    assert s2.get_task(t2["id"])["title"] == "二"


def test_bubble_phrases():
    from fastmesh1211.activity import ActivityManager
    with store._lock:
        store._ensure_loaded(); store._tasks.clear()
        store._operations.clear(); store._save_locked()
    t = store.create_task("气泡任务")
    mgr = ActivityManager()
    assert mgr.display().label == "操作"
    store.update_task(t["id"], status="waiting_user")
    disp = mgr.display()
    assert disp.label == "等你" and disp.dot == "blue"
    assert disp.task_status == "waiting"
    store.update_task(t["id"], status="completed")
    assert mgr.display().hidden

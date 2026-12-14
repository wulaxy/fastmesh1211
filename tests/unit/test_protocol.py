"""0.10.29 batch1: Task/Execution/Evidence protocol + timeline."""
import time

from fastapi.testclient import TestClient

from fastmesh1211.app import create_app
from fastmesh1211.protocol import ProtocolStore, store

H = {"X-FastMesh-Token": "unit-test-token"}
client = TestClient(create_app())


def test_task_lifecycle_and_timeline():
    r = client.post("/protocol/tasks", json={"title": "测试任务"},
                    headers=H)
    assert r.status_code == 200
    tid = r.json()["task"]["id"]
    r = client.post("/exec", json={"program": "python3",
                                   "args": ["-c", "pass"],
                                   "wait_seconds": 5},
                    headers={**H, "X-FastMesh-Task": tid})
    assert r.status_code == 200
    assert r.json()["protocol_task_id"] == tid
    task = client.get(f"/protocol/tasks/{tid}", headers=H).json()["task"]
    assert task["execution_count"] >= 1
    assert task["executions"][-1]["kind"] == "exec"
    assert task["executions"][-1]["evidence"]["effect_status"] == \
        "not_requested"
    r = client.post(f"/protocol/tasks/{tid}/complete", headers=H)
    assert r.json()["task"]["status"] == "completed"
    tl = client.get("/timeline", headers=H).json()["executions"]
    assert any(e["task_id"] == tid for e in tl)


def test_unregistered_write_creates_temp_task():
    before = len(store.list_tasks(200))
    r = client.post("/exec", json={"program": "python3",
                                   "args": ["-c", "pass"],
                                   "wait_seconds": 5}, headers=H)
    assert r.status_code == 200
    tid = r.json()["protocol_task_id"]
    task = client.get(f"/protocol/tasks/{tid}", headers=H).json()["task"]
    assert task["temporary"] is True
    assert task["title"] == "未登记操作"
    assert len(store.list_tasks(200)) >= before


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
    # Running-at-restart is unknown and needs reconciliation,
    # which outranks stale.
    assert got["status"] == "needs_reconciliation"
    assert got["executions"][-1]["outcome"] == "unknown"
    assert got["pending_reconciliation"] == 1


def test_bubble_phrases():
    from fastmesh1211.activity import ActivityManager
    with store._lock:
        store._ensure_loaded(); store._tasks.clear(); store._save_locked()
    t = store.create_task("气泡任务")
    mgr = ActivityManager()
    assert "等待 Agent" in mgr.display().text
    store.update_task(t["id"], status="waiting_user")
    assert "等待你" in mgr.display().text
    store.update_task(t["id"], status="completed")
    assert "已完成" in mgr.display().text

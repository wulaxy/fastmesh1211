"""0.10.30 P0: four-dimension results, strict/audit admission,
click/type/text-write idempotency, needs_reconciliation."""
import sys

import pytest
from fastapi.testclient import TestClient

from fastmesh1211.app import create_app
from fastmesh1211.config import _admission_mode
from fastmesh1211.core import settings
from fastmesh1211.protocol import store

H = {"X-FastMesh-Token": "unit-test-token"}
client = TestClient(create_app())


@pytest.fixture
def strict():
    old = settings.admission_mode
    settings.admission_mode = "strict"
    yield
    settings.admission_mode = old


def _register(title="P0 测试"):
    r = client.post("/protocol/tasks", json={"title": title},
                    headers=H)
    assert r.status_code == 200
    return r.json()["task"]["id"]


def _exec(tid, code):
    return client.post(
        "/exec",
        json={"program": sys.executable, "args": ["-c", code],
              "wait_seconds": 10},
        headers={**H, "X-FastMesh-Task": tid})


def test_admission_defaults(tmp_path):
    assert _admission_mode({}, {}, None) == "strict"
    cfg = tmp_path / "config.json"
    cfg.write_text("{}")
    assert _admission_mode({}, {}, cfg) == "audit"
    assert _admission_mode({}, {"admission_mode": "strict"},
                           cfg) == "strict"
    assert _admission_mode({"FASTMESH1211_ADMISSION_MODE": "audit"},
                           {}, None) == "audit"


def test_strict_rejects_unregistered_before_execution(strict,
                                                      tmp_path):
    target = tmp_path / "should-not-exist.txt"
    r = client.post("/files/text-write",
                    json={"path": str(target), "text": "x"},
                    headers=H)
    assert r.status_code == 428
    body = r.json()
    assert body["code"] == "TASK_NOT_REGISTERED"
    assert "POST /protocol/tasks" in body["instruction"]
    assert body["result"]["execution"] == "rejected"
    assert not target.exists()  # rejected before execution
    # Read-only and task registration stay exempt.
    assert client.get("/system", headers=H).status_code == 200
    tid = _register()
    r = client.post("/files/text-write",
                    json={"path": str(target), "text": "x"},
                    headers={**H, "X-FastMesh-Task": tid})
    assert r.status_code == 200 and target.exists()
    # Completed task no longer admits writes.
    client.post(f"/protocol/tasks/{tid}/complete", headers=H)
    r = client.post("/files/text-write",
                    json={"path": str(target), "text": "y"},
                    headers={**H, "X-FastMesh-Task": tid})
    assert r.status_code == 428


def test_audit_allows_and_records_would_reject(tmp_path):
    assert settings.admission_mode == "audit"
    target = tmp_path / "audit.txt"
    r = client.post("/files/text-write",
                    json={"path": str(target), "text": "x"},
                    headers=H)
    assert r.status_code == 200
    task = client.get(
        f"/protocol/tasks/{r.json()['protocol_task_id']}",
        headers=H).json()["task"]
    assert task["temporary"] is True
    assert task["executions"][-1]["would_reject"] is True


def test_exec_nonzero_is_failed_four_dimensions():
    tid = _register("退出码诚实性")
    r = _exec(tid, "import sys; sys.exit(3)")
    assert r.status_code == 200  # transport ok...
    body = r.json()
    assert body["status"] == "failed"
    assert body["returncode"] == 3
    assert body["result"] == {
        "transport": "ok", "execution": "failed",
        "verification": "not_requested", "task": "active"}
    task = client.get(f"/protocol/tasks/{tid}",
                      headers=H).json()["task"]
    ex = task["executions"][-1]
    assert ex["outcome"] == "failed"
    assert ex["result"]["execution"] == "failed"


def test_text_write_idempotency_and_conflict(tmp_path):
    tid = _register("幂等写文件")
    target = tmp_path / "idem.txt"
    payload = {"path": str(target), "text": "hello",
               "request_id": "p0-text-1"}
    hdrs = {**H, "X-FastMesh-Task": tid}
    r1 = client.post("/files/text-write", json=payload, headers=hdrs)
    assert r1.status_code == 200
    assert r1.json()["deduplicated"] is False
    target.write_text("changed-by-owner")
    r2 = client.post("/files/text-write", json=payload, headers=hdrs)
    assert r2.json()["deduplicated"] is True
    # Not re-executed: owner's later edit survives.
    assert target.read_text() == "changed-by-owner"
    r3 = client.post("/files/text-write",
                     json={**payload, "text": "different"},
                     headers=hdrs)
    assert r3.status_code == 409
    assert r3.json()["detail"]["code"] == "REQUEST_ID_CONFLICT"


def test_click_type_idempotency_registry(monkeypatch):
    """Click/type share run_idempotent; stub native input."""
    from fastmesh1211 import gui
    calls = {"click": 0, "type": 0}
    monkeypatch.setattr(gui, "_screen_size", lambda: (1920, 1080))
    monkeypatch.setattr(gui.win_input, "click",
                        lambda *a: calls.__setitem__(
                            "click", calls["click"] + 1))
    monkeypatch.setattr(gui.win_input, "cursor_pos",
                        lambda: (10, 10))
    monkeypatch.setattr(
        gui.win_input, "type_unicode_abortable",
        lambda text, should_abort=None: (
            calls.__setitem__("type", calls["type"] + 1),
            len(text))[1])
    tid = _register("幂等点击打字")
    hdrs = {**H, "X-FastMesh-Task": tid}
    click = {"x": 10, "y": 10, "request_id": "p0-click-1"}
    assert client.post("/gui/click", json=click,
                       headers=hdrs).json()["deduplicated"] is False
    assert client.post("/gui/click", json=click,
                       headers=hdrs).json()["deduplicated"] is True
    assert calls["click"] == 1
    conflict = client.post("/gui/click",
                           json={**click, "x": 99}, headers=hdrs)
    assert conflict.status_code == 409
    typ = {"text": "abc", "request_id": "p0-type-1"}
    assert client.post("/gui/type", json=typ,
                       headers=hdrs).json()["deduplicated"] is False
    assert client.post("/gui/type", json=typ,
                       headers=hdrs).json()["deduplicated"] is True
    assert calls["type"] == 1


def test_reconciliation_blocks_completion():
    tid = _register("待核对")
    ex = store.record_execution(
        tid, kind="gui", summary="click submit", outcome="done",
        evidence={"effect_status": "not_confirmed"})
    assert ex["reconciliation"]["state"] == "needed"
    assert ex["result"]["task"] == "needs_reconciliation"
    r = client.post(f"/protocol/tasks/{tid}/complete", headers=H)
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "RECONCILIATION_REQUIRED"
    # Bubble phrase precedence.
    from fastmesh1211.activity import ActivityManager
    assert "结果未确认" in ActivityManager().display().text
    r = client.post(f"/protocol/tasks/{tid}/reconcile",
                    json={"execution_id": ex["id"],
                          "action": "confirm",
                          "note": "checked UI, submitted"},
                    headers=H)
    assert r.status_code == 200
    assert r.json()["task"]["status"] == "active"
    assert r.json()["task"]["pending_reconciliation"] == 0
    r = client.post(f"/protocol/tasks/{tid}/complete", headers=H)
    assert r.json()["task"]["status"] == "completed"


def test_violated_and_unknown_need_reconciliation():
    tid = _register("待核对2")
    for effect in ("violated", "unknown"):
        ex = store.record_execution(
            tid, kind="gui", summary="x", outcome="done",
            evidence={"effect_status": effect})
        assert ex["reconciliation"]["state"] == "needed"
        store.reconcile(tid, ex["id"], "void")
    task = store.get_task(tid)
    assert task["pending_reconciliation"] == 0
    store.update_task(tid, status="completed")

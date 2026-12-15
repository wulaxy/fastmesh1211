"""0.10.38 ceremony reduction (design section 15), three stages:

1. Server execution model: Operation first-class auto-created
   before every controlled write, no auto Task, idle=stale only,
   operation-vs-goal verification four-state, unknown ->
   Operation reconciliation blocking only its replay, lease
   actor+instance, wrong task_id rejected never downgraded,
   428 gone, derived activity, default verify templates.
2. SDK/MCP simplification: intent only, no registration ceremony.
3. Owner visibility: bubble/panel agent+derived+intent, session
   grouping display-only.

Backward compat kept: explicit task, delegation, L3 panel-only,
GUI fencing, identity-card capabilities, mailbox four words,
requires_gui, instance_id (covered here + existing suites).
"""
import sys
import time

import pytest
from fastapi.testclient import TestClient

from fastmesh1211.app import create_app
from fastmesh1211.core import settings
from fastmesh1211.protocol import (
    ProtocolStore,
    store,
    verification_category,
)

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))


@pytest.fixture(autouse=True)
def clean_store():
    with store._lock:
        store._ensure_loaded()
        store._tasks.clear()
        store._operations.clear()
        store._save_locked()
    yield


def _write(path, text="x", headers=None, **kw):
    return client.post(
        "/files/text-write",
        json={"path": str(path), "text": text, **kw},
        headers={**H, **(headers or {})})


# ------------------------------------------------------------ stage 1
def test_write_without_registration_creates_operation(tmp_path):
    target = tmp_path / "a.txt"
    r = _write(target, "hello")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["protocol_task_id"] is None
    assert body["operation_id"] == body["execution_id"]
    # 0.10.39: slim result by default (full dimensions in the
    # operation record / ?detail=1).
    assert body["result"] == {
        "status": "done", "verification_category": "success",
        "needs_reconciliation": False,
        "operation_id": body["operation_id"]}
    assert body["mailbox_unread"] == 0
    assert store.list_tasks(10) == []  # no auto Task
    op = store.get_operation(body["operation_id"])
    assert op["title"] == "写入文本文件"
    assert op["session_id"] and op["agent_id"]


def test_operation_persisted_before_execution(tmp_path):
    """The exec'd program can already see its own running
    Operation record on disk: record-first, execute-second."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json,sys\n"
        "raw=json.load(open(sys.argv[1],encoding='utf-8'))\n"
        "ops=list(raw.get('operations',{}).values())\n"
        "print(any(o.get('status')=='running' and "
        "o.get('path')=='/exec' for o in ops))\n")
    r = client.post(
        "/exec",
        json={"program": sys.executable,
              "args": [str(probe),
                       str(settings.data_dir / "protocol.json")],
              "wait_seconds": 10},
        headers=H)
    assert r.status_code == 200, r.text
    assert "True" in (r.json().get("stdout") or "")


def test_operation_record_failure_blocks_execution(tmp_path,
                                                    monkeypatch):
    target = tmp_path / "blocked.txt"

    def boom(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(store, "_save_locked",
                        lambda strict=False: boom()
                        if strict else None)
    r = _write(target)
    assert r.status_code == 500
    assert r.json()["code"] == "OPERATION_RECORD_FAILED"
    assert not target.exists()  # never executed unrecorded


def test_wrong_task_id_rejected_never_downgraded(tmp_path):
    target = tmp_path / "b.txt"
    _write(target, "orig")
    for tid, code, status in (
            ("missing1", "TASK_NOT_FOUND", 404),):
        r = _write(target, "new",
                   headers={"X-FastMesh-Task": tid})
        assert r.status_code == status
        assert r.json()["code"] == code
        assert target.read_text() == "orig"
    # Terminal task.
    tid = client.post("/protocol/tasks", json={"title": "t"},
                      headers=H).json()["task"]["id"]
    client.post(f"/protocol/tasks/{tid}/complete", headers=H)
    r = _write(target, "new", headers={"X-FastMesh-Task": tid})
    assert r.status_code == 409
    assert r.json()["code"] == "TASK_TERMINAL"
    assert target.read_text() == "orig"
    # Intent lane same rule.
    r = client.post("/intent", json={
        "intent": "observe_readonly", "params": {"scope": "windows"}},
        headers={**H, "X-FastMesh-Task": "missing1"})
    assert r.status_code == 404


def test_no_428_anywhere_in_write_paths(tmp_path):
    assert _write(tmp_path / "c.txt").status_code == 200
    r = client.get("/protocol/admission", headers=H)
    assert r.json()["task_required"] is False
    assert r.json()["admission"] == "identity_capability"


def test_verification_categories():
    assert verification_category(
        "done", {"effect_status": "confirmed"}) == "success"
    assert verification_category(
        "done", {"effect_status": "insufficient"}) == \
        "success_insufficient_verification"
    assert verification_category(
        "done", {"effect_status": "not_requested"}) == \
        "success_insufficient_verification"
    assert verification_category(
        "done", {"effect_status": "not_confirmed"}) == "unknown"
    assert verification_category("unknown", None) == "unknown"
    assert verification_category("failed", None) == "failed"
    assert verification_category("rejected", None) == "rejected"


def test_click_insufficient_not_reconciliation(monkeypatch):
    from fastmesh1211 import gui
    monkeypatch.setattr(gui, "_screen_size", lambda: (800, 600))
    monkeypatch.setattr(gui.win_input, "click", lambda *a: None)
    monkeypatch.setattr(gui.win_input, "cursor_pos", lambda: (1, 1))
    r = client.post("/gui/click", json={"x": 1, "y": 1}, headers=H)
    assert r.status_code == 200
    op = store.get_operation(r.json()["operation_id"])
    assert op["verification_category"] == \
        "success_insufficient_verification"
    assert not op.get("reconciliation")
    # Identical click again: not blocked (no recon pending).
    r2 = client.post("/gui/click", json={"x": 1, "y": 1}, headers=H)
    assert r2.status_code == 200


def test_unknown_blocks_replay_only_itself(tmp_path):
    """Unknown-result op -> reconciliation; identical replay 409;
    other operations proceed; reconcile unblocks."""
    target = tmp_path / "u.txt"
    # Seed an unknown operation with the exact fingerprint the
    # middleware will compute for this write.
    # Seed via a real write, then flip it to unknown (the stored
    # fingerprint is the real middleware-computed one).
    r = _write(target, "x")
    assert r.status_code == 200
    op_id = r.json()["operation_id"]
    with store._lock:
        op = store._operations[op_id]
        op["status"] = op["outcome"] = "unknown"
        op["verification_category"] = "unknown"
        op["evidence"] = {"effect_status": "unknown"}
        op["reconciliation"] = {"state": "needed",
                                "reason": "test unknown"}
        # fingerprint must match the replay's raw body: recompute
        # from what httpx sent is fragile; pin both sides by
        # using request_id-free identical call below and copying
        # the stored fingerprint (already the real one).
        store._save_locked()
    r2 = _write(target, "x")
    assert r2.status_code == 409, r2.text
    assert r2.json()["code"] == "RECONCILIATION_REQUIRED"
    assert r2.json()["pending_operation_id"] == op_id
    # Other work proceeds.
    r3 = _write(tmp_path / "other.txt", "y")
    assert r3.status_code == 200
    # Reconcile via Operation endpoint unblocks replay.
    rr = client.post(f"/protocol/operations/{op_id}/reconcile",
                     json={"action": "confirm", "note": "checked"},
                     headers=H)
    assert rr.status_code == 200
    assert _write(target, "x").status_code == 200


def test_idle_stale_never_auto_completed(tmp_path):
    s = ProtocolStore(data_dir=tmp_path, stale_seconds=0.01)
    t = s.create_task("长目标")
    time.sleep(0.02)
    assert s.get_task(t["id"])["status"] == "stale"
    time.sleep(0.02)
    assert s.get_task(t["id"])["status"] == "stale"  # not completed
    # Running op at restart -> unknown + reconciliation.
    op = s.begin_operation(None, kind="exec", summary="x",
                           agent_id="legacy")
    s2 = ProtocolStore(data_dir=tmp_path)
    got = s2.get_operation(op["id"])
    assert got["status"] == "unknown"
    assert got["reconciliation"]["state"] == "needed"


def test_lease_binds_actor_instance_not_task():
    from fastmesh1211.agents import GuiLease, Identity
    lease = GuiLease(idle_seconds=300)
    me = Identity(agent_id="agent-a", display_name="Muse",
                  tier="operate")
    granted, holder = lease.acquire(me, "task1", "任务一",
                                    instance_id="inst-a")
    assert granted and holder["holder_instance_id"] == "inst-a"
    # Same agent, other instance: conflict with holder facts.
    granted, holder = lease.acquire(me, None, "",
                                    instance_id="inst-b")
    assert not granted
    assert holder["holder_instance_id"] == "inst-a"
    assert holder["holder_task_title"] == "任务一"
    assert holder["last_activity_at"]
    # Fencing validate respects instance.
    epoch = lease.current()["lease_epoch"]
    assert lease.validate("agent-a", epoch, "inst-a")
    assert not lease.validate("agent-a", epoch, "inst-b")
    # Task completion does not release (store-level: no coupling).
    tid = client.post("/protocol/tasks", json={"title": "租约"},
                      headers=H).json()["task"]["id"]
    from fastmesh1211.agents import gui_lease
    gui_lease.reset()
    legacy = Identity(agent_id="legacy", display_name="旧",
                      tier="operate")
    gui_lease.acquire(legacy, tid, "租约", instance_id="i1")
    client.post(f"/protocol/tasks/{tid}/complete", headers=H)
    assert gui_lease.current() is not None
    gui_lease.reset()


def test_derived_activity_and_intent_carry(tmp_path):
    import urllib.parse
    intent = urllib.parse.quote("整理下载文件夹")
    r = _write(tmp_path / "d.txt", "x",
               headers={"X-FastMesh-Intent": intent,
                        "X-FastMesh-Instance-Id": "inst-1"})
    assert r.status_code == 200
    act = store.derived_activity()
    assert act["phrase"] == "最近执行"
    assert act["intent"] == "整理下载文件夹"
    assert act["source"] == "derived-from-operations"
    # Next op same instance without intent: carried.
    _write(tmp_path / "e.txt", "y",
           headers={"X-FastMesh-Instance-Id": "inst-1"})
    assert store.derived_activity()["intent"] == "整理下载文件夹"
    # No intent at all: fine, title shown.
    with store._lock:
        store._operations.clear(); store._save_locked()
    _write(tmp_path / "f.txt", "z")
    act = store.derived_activity()
    assert act["intent"] == "" and act["title"]


def test_session_grouping_display_only(tmp_path):
    _write(tmp_path / "s1.txt", "1",
           headers={"X-FastMesh-Instance-Id": "sess-inst"})
    _write(tmp_path / "s2.txt", "2",
           headers={"X-FastMesh-Instance-Id": "sess-inst"})
    sessions = store.sessions()
    assert sessions and sessions[0]["operation_count"] == 2
    assert sessions[0]["is_task"] is False
    assert "非任务" in sessions[0]["label"]
    r = client.get("/protocol/sessions", headers=H)
    assert r.status_code == 200
    assert r.json()["sessions"][0]["is_task"] is False
    # Sessions never appear as tasks.
    assert store.list_tasks(10) == []


def test_explicit_task_still_works_and_blocks_completion(tmp_path):
    tid = client.post(
        "/protocol/tasks",
        json={"title": "显式任务", "requires_gui": True},
        headers=H).json()["task"]["id"]
    r = _write(tmp_path / "g.txt", "x",
               headers={"X-FastMesh-Task": tid})
    assert r.json()["protocol_task_id"] == tid
    task = store.get_task(tid)
    assert task["requires_gui"] is True
    assert task["execution_count"] == 1
    assert task["executions"][0]["id"] == r.json()["operation_id"]
    # Unknown op on the task blocks completion until reconciled.
    ex = store.record_execution(
        tid, kind="gui", summary="click", outcome="unknown")
    assert client.post(f"/protocol/tasks/{tid}/complete",
                       headers=H).status_code == 409
    client.post(f"/protocol/operations/{ex['id']}/reconcile",
                json={"action": "void"}, headers=H)
    assert client.post(f"/protocol/tasks/{tid}/complete",
                       headers=H).status_code == 200


def test_capability_still_enforced_taskless(tmp_path):
    """Identity-card capability admission unchanged: a readonly
    identity cannot write even though no task is needed.
    (Direct store/middleware level via agents fixture is covered
    in test_mailbox_identity; here: admission endpoint shape.)"""
    r = client.get("/protocol/admission", headers=H)
    assert r.json()["operation_recording"] == \
        "automatic-before-execution"


# ------------------------------------------------------------ stage 2
def test_sdk_no_ceremony_and_intent_header():
    from fastmesh1211.client import FastMesh1211Client
    c = FastMesh1211Client("http://127.0.0.1:8001",
                           agent_id="agent-a")
    assert c.protocol_task_id is None
    c.set_intent("写周报")
    headers = c._auth_headers()
    assert "X-FastMesh-Intent" in headers
    assert "X-FastMesh-Task" not in headers
    # reconcile routes to operation endpoint (taskless).
    seen = {}
    c.request = lambda m, p, b=None, **kw: seen.update(
        method=m, path=p, body=b) or {}
    c.reconcile("op123", "confirm")
    assert seen["path"] == "/protocol/operations/op123/reconcile"


def test_mcp_descriptions_no_ceremony():
    from fastmesh1211.mcp_server import CORE_TOOLS, TOOL_DESCRIPTIONS
    assert "protocol_task" not in CORE_TOOLS
    assert "REQUIRED first" not in TOOL_DESCRIPTIONS["protocol_task"]
    assert "428" not in TOOL_DESCRIPTIONS["intent"]
    for name in ("operations", "derived_activity", "set_intent",
                 "reconcile"):
        assert name in TOOL_DESCRIPTIONS


# ------------------------------------------------------------ stage 3
def test_bubble_agent_derived_intent(tmp_path):
    import urllib.parse

    from fastmesh1211.activity import ActivityManager
    _write(tmp_path / "h.txt", "x", headers={
        "X-FastMesh-Intent": urllib.parse.quote("备份照片")})
    # 0.10.49: intent/task detail left the bubble (panel only);
    # a finished write leaves the bubble hidden.
    disp = ActivityManager().display()
    assert "备份照片" not in disp.text
    assert disp.hidden


def test_panel_timeline_data(tmp_path):
    _write(tmp_path / "i.txt", "x")
    from fastmesh1211.desktop import PanelApi
    data = PanelApi(None).get_timeline(10)
    assert data["operations"]
    assert data["sessions"]
    assert data["activity"]["phrase"] == "最近执行"
    assert data["stats"]["totals"]["taskless_operations"] >= 1
    # Panel reconcile works taskless.
    op = store.record_execution(None, kind="gui", summary="x",
                                outcome="unknown")
    out = PanelApi(None).reconcile_execution("", op["id"], "confirm")
    assert out["ok"] is True


def test_timeline_and_agents_carry_activity(tmp_path):
    _write(tmp_path / "j.txt", "x")
    tl = client.get("/timeline", headers=H).json()
    # 0.10.39 slim timeline: summary executions, no duplicated
    # operations list; detail=1 keeps the full old payload.
    assert tl["executions"] and tl["sessions"]
    assert "operations" not in tl
    full = client.get("/timeline?detail=1", headers=H).json()
    assert full["operations"] and full["executions"]
    assert tl["activity"]["state"] == "recent"
    agents = client.get("/agents", headers=H).json()
    assert "legacy" not in agents
    snap = client.get("/snapshot", headers=H).json()
    assert snap["capabilities"]["operation_first"] is True
    assert snap["capabilities"]["task_optional"] is True
    assert snap["activity"]["phrase"] == "最近执行"

"""Regression: FastMesh owner-reconciliation flow removed.

Unknown/unconfirmed results are ordinary timeline logs; they never
queue for the owner, never block task completion, and never keep a
bubble hanging. Legacy records carrying the old state still load
(log kept, state cleared). Idempotency by request_id and L3 prior
owner approval remain in place.
"""
import json
import time

from fastapi.testclient import TestClient

from fastmesh1211.app import create_app
from fastmesh1211.desktop import PANEL_HTML, PanelApi
from fastmesh1211.protocol import ProtocolStore, store

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))


def test_unconfirmed_result_is_plain_log_task_completes():
    tid = client.post("/protocol/tasks",
                      json={"title": "验证失败回归"},
                      headers=H).json()["task"]["id"]
    ex = store.record_execution(
        tid, kind="gui", summary="click submit", outcome="done",
        evidence={"effect_status": "not_confirmed"})
    assert ex["status"] == "done"
    assert ex["verification_category"] == "unknown"
    assert "reconciliation" not in ex
    # No queue, derived activity not waiting for owner, bubble no
    # reconciliation candidate.
    assert store.derived_activity()["state"] != "needs_reconciliation"
    assert not any(c.get("kind") == "reconciliation"
                   for c in store.bubble_candidates())
    # Task completes normally.
    r = client.post(f"/protocol/tasks/{tid}/complete", headers=H)
    assert r.status_code == 200
    assert r.json()["task"]["status"] == "completed"
    # Timeline/stats stay ordinary: no owner queue fields.
    tl = client.get("/timeline?limit=50", headers=H).json()
    row = next(e for e in tl["executions"]
               if e["id"] == ex["id"])
    assert "needs_reconciliation" not in row
    assert row["verification_category"] == "unknown"
    stats = client.get("/protocol/stats", headers=H).json()["stats"]
    assert "pending_reconciliation" not in stats["totals"]


def test_panel_has_no_reconcile_card_red_dot_or_buttons(
        tmp_path, monkeypatch):
    from fastmesh1211 import desktop
    s = ProtocolStore(data_dir=tmp_path)
    tid = s.create_task("面板回归", owner_agent_id="unit-test")["id"]
    s.record_execution(tid, kind="gui", summary="click",
                       evidence={"effect_status": "unknown"})
    monkeypatch.setattr(desktop.settings, "data_dir", tmp_path)
    ov = PanelApi(None).get_overview()
    assert "reconcile" not in ov
    assert "reconcile_count" not in ov
    assert ov["badges"]["timeline"] == 0
    assert "没有需要你处理的事" in PANEL_HTML
    for gone in ("需要你核对", "确认生效", "作废",
                 'data-f="recon"', "reconcileExec"):
        assert gone not in PANEL_HTML


def test_unconfirmed_bubble_expires_by_normal_activity(tmp_path):
    s = ProtocolStore(data_dir=tmp_path)
    now = time.time()
    op = s.begin_operation(None, kind="gui", summary="click",
                           agent_id="agent-a", started_at=now - 2)
    s.finish_operation(op["id"], outcome="done",
                       evidence={"effect_status": "unknown"},
                       finished_at=now - 1)
    act = s.derived_activity("agent-a")
    assert act["state"] == "recent"
    assert act["phrase"] != "等待核对"
    assert s.bubble_candidates() == []
    # Old unknown result has expired (same normal window as any
    # activity), so nothing hangs on screen.
    old = now - 4000
    op2 = s.begin_operation(None, kind="gui", summary="old",
                            agent_id="agent-b", started_at=old - 1)
    s.finish_operation(op2["id"], outcome="unknown",
                       evidence={"effect_status": "unknown"},
                       finished_at=old)
    assert s.derived_activity("agent-b") is None
    assert s.bubble_candidates() == []


def test_same_request_id_never_re_executes(tmp_path):
    target = tmp_path / "idem.txt"
    payload = {"path": str(target), "text": "first",
               "request_id": "dup-remove-recon-1"}
    r1 = client.post("/files/text-write", json=payload, headers=H)
    assert r1.status_code == 200
    assert r1.json()["deduplicated"] is False
    target.write_text("owner edit", encoding="utf-8")
    r2 = client.post("/files/text-write", json=payload, headers=H)
    assert r2.status_code == 200
    assert r2.json()["deduplicated"] is True
    assert target.read_text(encoding="utf-8") == "owner edit"
    r3 = client.post("/files/text-write",
                     json={**payload, "text": "different"},
                     headers=H)
    assert r3.status_code == 409
    assert r3.json()["detail"]["code"] == "REQUEST_ID_CONFLICT"


def test_l3_still_requires_prior_owner_approval(monkeypatch):
    from fastmesh1211 import intent as intent_mod
    params = {"window": {"title_contains": "x"},
              "fields": [{"name": "支付金额", "value": "9"}]}
    r = client.post("/intent", json={"intent": "fill_form",
                                     "params": params},
                    headers=H)
    assert r.status_code == 409
    assert r.json()["code"] == "CONFIRMATION_REQUIRED"
    r = client.post("/intent/confirmations",
                    json={"intent": "fill_form", "params": params},
                    headers=H)
    assert r.status_code == 200
    cid = r.json()["confirmation"]["id"]
    assert r.json()["lane"] == "L3"
    r = client.post("/intent", json={
        "intent": "fill_form", "params": params,
        "confirmation_id": cid}, headers=H)
    assert r.status_code == 409
    assert r.json()["code"] == "CONFIRMATION_PENDING"
    calls = []

    def fake_execute(cap_id, p, cap, ctx):
        calls.append(cap_id)
        return ({"submitted": False},
                {"effect_status": "confirmed"})

    monkeypatch.setattr(intent_mod, "_execute", fake_execute)
    monkeypatch.setattr(intent_mod.activity, "is_locked",
                        lambda: False)
    intent_mod.confirmations.decide(cid, True)
    r = client.post("/intent", json={
        "intent": "fill_form", "params": params,
        "confirmation_id": cid}, headers=H)
    assert r.status_code == 200, r.text
    assert calls == ["fill_form"]
    # Single-use.
    r = client.post("/intent", json={
        "intent": "fill_form", "params": params,
        "confirmation_id": cid}, headers=H)
    assert r.status_code == 409
    assert r.json()["code"] == "CONFIRMATION_CONSUMED"


def test_legacy_pending_data_loads_without_queue(tmp_path):
    now = time.time()
    task = {
        "id": "legacy1", "title": "旧待核对任务",
        "status": "needs_reconciliation",
        "created_at": now - 10, "updated_at": now - 10,
        "last_activity_at": now - 10,
        "owner_agent_id": "unit-test",
        "auth_principal": "unit-test",
        "parent_task_id": None, "claimed_actor_id": "",
        "executions": [{
            "id": "ex-legacy", "kind": "gui", "title": "点击",
            "outcome": "unknown",
            "verification_category": "unknown",
            "started_at": now - 9, "finished_at": now - 8,
            "reconciliation": {"state": "needed",
                               "reason": "verification not_confirmed"},
        }],
    }
    op = {
        "id": "op-legacy", "operation_id": "op-legacy",
        "agent_id": "unit-test", "kind": "exec", "title": "执行命令",
        "summary": "POST /exec", "status": "unknown",
        "outcome": "unknown", "started_at": now - 7,
        "finished_at": now - 6, "verification_category": "unknown",
        "evidence": {"effect_status": "not_confirmed"},
        "reconciliation": {"state": "needed",
                           "reason": "verification not_confirmed"},
    }
    (tmp_path / "protocol.json").write_text(json.dumps({
        "tasks": {"legacy1": task},
        "operations": {"op-legacy": op},
    }), encoding="utf-8")
    s = ProtocolStore(data_dir=tmp_path,
                      restart_honesty=False)
    got_task = s.get_task("legacy1")
    assert got_task["status"] == "active"
    assert "pending_reconciliation" not in got_task
    ex = got_task["executions"][0]
    assert ex["id"] == "ex-legacy" and ex["outcome"] == "unknown"
    assert "reconciliation" not in ex
    got_op = s.get_operation("op-legacy")
    assert got_op["status"] == "unknown"
    assert got_op["evidence"]["effect_status"] == "not_confirmed"
    assert "reconciliation" not in got_op
    # Persisted normalization: no old state remains.
    raw = json.loads((tmp_path / "protocol.json").read_text(
        encoding="utf-8"))
    assert raw["tasks"]["legacy1"]["status"] == "active"
    assert "reconciliation" not in raw["tasks"]["legacy1"]["executions"][0]
    assert "reconciliation" not in raw["operations"]["op-legacy"]
    # Logs remain and the task completes/closes normally.
    assert len(s.timeline(10)) == 2
    assert s.update_task("legacy1", status="completed")["status"] == \
        "completed"
    # Removed HTTP route no longer exists.
    r = client.post("/protocol/operations/op-legacy/reconcile",
                    json={"action": "confirm"}, headers=H)
    assert r.status_code in (404, 405)

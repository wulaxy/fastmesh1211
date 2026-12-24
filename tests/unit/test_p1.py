"""0.10.31 P1: subtask tree, actor metadata, conflict hint,
trusted stats, SDK auto-injection."""
import pytest
from fastapi import HTTPException

from fastmesh1211 import activity, lifecycle
from fastmesh1211.client import FastMesh1211Client
from fastmesh1211.protocol import ProtocolStore


@pytest.fixture()
def store(tmp_path):
    return ProtocolStore(data_dir=tmp_path)


def test_subtask_tree_and_parent_block(store):
    parent = store.create_task("父", claimed_actor_id="main")
    child = store.create_task("子", parent_task_id=parent["id"],
                              claimed_actor_id="sub-1",
                              note="派活")
    assert child["depth"] == 1
    assert child["claimed_actor_id"] == "sub-1"
    assert child["auth_principal"] == "legacy"  # history bucket (no owner passed)
    with pytest.raises(HTTPException) as ei:
        store.update_task(parent["id"], status="completed")
    assert ei.value.status_code == 409
    assert ei.value.detail["code"] == "CHILD_TASKS_OPEN"
    store.update_task(child["id"], status="completed")
    done = store.update_task(parent["id"], status="completed")
    assert done["status"] == "completed"
    roots = store.task_tree()
    assert roots[0]["children"][0]["title"] == "子"


def test_parent_invalid_and_terminal(store):
    with pytest.raises(HTTPException):
        store.create_task("x", parent_task_id="nope")
    p = store.create_task("p")
    store.update_task(p["id"], status="completed")
    with pytest.raises(HTTPException) as ei:
        store.create_task("x", parent_task_id=p["id"])
    assert ei.value.detail["code"] == "PARENT_TASK_TERMINAL"


def test_stats_server_derived(store):
    t = store.create_task("t")
    store.record_execution(t["id"], kind="screenshot", summary="s")
    store.record_execution(t["id"], kind="exec", summary="e",
                           outcome="failed")
    store.record_execution(
        t["id"], kind="gui", summary="g",
        evidence={"effect_status": "not_confirmed"})
    store.record_execution(None, kind="file", summary="r",
                           outcome="rejected",
                           rejected_unregistered=True)
    st = store.stats()
    assert st["source"] == "server-derived"
    tot = st["totals"]
    assert tot["screenshots"] == 1 and tot["failed"] == 1
    assert tot["unconfirmed"] == 1
    assert tot["rejected_unregistered"] == 1
    assert "pending_reconciliation" not in tot
    assert all("pending_reconciliation" not in r
               for r in st["per_agent"])
    row = [r for r in st["per_task"] if r["task_id"] == t["id"]][0]
    assert "pending_reconciliation" not in row
    assert row["screenshots"] == 1


def test_conflict_hints_distinguish_holder():
    exc = activity.user_takeover_error()
    assert exc.status_code == 423
    assert exc.detail["conflict_kind"] == "user_takeover"
    assert exc.detail["holder"] == "owner"
    assert exc.detail["do_not_retry"] is True
    assert exc.detail["wait_endpoint"] == "/gui/wait-resume"
    # GUI_BUSY: hold lock, second acquire times out fast
    lifecycle._gui_lock.acquire()
    lifecycle._gui_holder["task_id"] = "holder1"
    old = lifecycle.GUI_QUEUE_WAIT
    lifecycle.GUI_QUEUE_WAIT = 0.05
    try:
        gen = lifecycle.gui_serial(request=None)
        with pytest.raises(HTTPException) as ei:
            next(gen)
    finally:
        lifecycle.GUI_QUEUE_WAIT = old
        lifecycle._gui_holder["task_id"] = None
        lifecycle._gui_lock.release()
    assert ei.value.detail["conflict_kind"] == "other_agent"
    assert ei.value.detail["holder_task_id"] == "holder1"
    assert ei.value.detail["do_not_retry"] is True


def test_sdk_auto_inject_and_scope(monkeypatch):
    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append((method, path, body))
        if path == "/protocol/tasks":
            return {"task": {"id": "t" + str(len(calls))}}
        return {"ok": True, "task": {"id": "x"}}

    monkeypatch.setattr(c, "request", fake_request)
    with c.task_scope("job") as tid:
        assert c.protocol_task_id == tid
        c.click(1, 2)
        body = calls[-1][2]
        assert body["request_id"]  # auto-generated
    assert c.protocol_task_id is None
    assert calls[-1][1].endswith("/complete")
    # exception: no fake completion
    calls.clear()
    with pytest.raises(RuntimeError):
        with c.task_scope("job2"):
            raise RuntimeError("boom")
    assert not any("/complete" in p for _, p, _ in calls)

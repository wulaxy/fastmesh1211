import sys
sys.path.insert(0, "src")
from fastmesh1211.protocol import ProtocolStore


def _store(tmp_path):
    return ProtocolStore(data_dir=str(tmp_path))


def _op(store, task_id, agent="agent-a"):
    # Minimal operation record via public begin/finish if present,
    # else inject directly into the operations dict.
    op = {"id": f"op-{task_id}", "agent_id": agent,
          "task_id": task_id, "title": "执行命令",
          "status": "running", "started_at": 9999999999.0,
          "finished_at": None, "intent": "", "instance_id": "i1",
          "session_id": "s1", "verification_category": None,
          "reconciliation": {"state": "none"}}
    store._operations[op["id"]] = op
    return op


def test_actor_fields():
    f = ProtocolStore.actor_fields
    assert f(None) == {"is_subagent": False, "actor_label": ""}
    assert f({})["is_subagent"] is False
    assert f({"parent_task_id": "p"})["actor_label"] == "子代理操作中"
    assert f({"claimed_actor_id": "child-1"})["is_subagent"] is True


def test_derived_activity_child_vs_main(tmp_path):
    store = _store(tmp_path)
    parent = store.create_task("父任务", owner_agent_id="agent-a")
    child = store.create_task("子任务", owner_agent_id="agent-a",
                              parent_task_id=parent["id"],
                              claimed_actor_id="child-1")
    _op(store, child["id"])
    act = store.derived_activity("agent-a")
    assert act["is_subagent"] is True
    assert act["actor_label"] == "子代理操作中"
    rows = store.timeline(10)
    row = [r for r in rows if r.get("task_id") == child["id"]][0]
    assert row["is_subagent"] is True
    assert row["actor_label"] == "子代理操作中"
    # Main agent operation: no label.
    _op(store, parent["id"])
    store._operations[f"op-{parent['id']}"]["started_at"] += 10
    act = store.derived_activity("agent-a")
    assert act["is_subagent"] is False
    assert act["actor_label"] == ""


def test_bubble_text_subagent(tmp_path, monkeypatch):
    import fastmesh1211.protocol as proto
    import fastmesh1211.activity as activity
    store = _store(tmp_path)
    parent = store.create_task("父任务", owner_agent_id="agent-a")
    child = store.create_task("子任务", owner_agent_id="agent-a",
                              parent_task_id=parent["id"],
                              claimed_actor_id="child-1")
    _op(store, child["id"])
    monkeypatch.setattr(proto, "store", store)
    disp = activity.ActivityManager().display()
    assert disp.label == "子代理"
    assert disp.task == "子任务"
    assert "子代理操作中" not in disp.text
    assert disp.text == "agent-a · 子代理·子任务" or \
        disp.text.endswith("· 子代理·子任务")
    assert disp.operation == "处理任务"
    assert disp.duration_text

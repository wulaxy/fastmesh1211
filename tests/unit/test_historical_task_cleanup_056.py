"""0.10.56: historical tasks nobody owns get cleaned up.

Pre-multi-agent tasks belong to the legacy bucket, so every
bound agent closing one got 403 TASK_NOT_OWNED and they hung
forever. Now: idle >1h historical tasks auto-archive (system),
and the owner panel can close any task.
"""
import json
import time

import pytest
from fastapi import HTTPException

from fastmesh1211.protocol import ProtocolStore


def _seed(tmp_path, tasks, operations=None):
    (tmp_path / "protocol.json").write_text(json.dumps(
        {"tasks": {t["id"]: t for t in tasks},
         "operations": operations or {}}), encoding="utf-8")
    return ProtocolStore(data_dir=tmp_path,
                         restart_honesty=False)


def _task(tid, *, owner="legacy", age=7200, status="stale",
          executions=None, parent=None):
    now = time.time()
    return {"id": tid, "title": f"任务{tid}", "status": status,
            "created_at": now - age, "updated_at": now - age,
            "last_activity_at": now - age,
            "owner_agent_id": owner, "auth_principal": owner,
            "parent_task_id": parent, "claimed_actor_id": "",
            "executions": executions or []}


def test_old_historical_task_auto_archives_on_load(tmp_path):
    store = _seed(tmp_path, [_task("old1"), _task("old2")])
    tasks = {t["id"]: t for t in store.list_tasks()}
    for tid in ("old1", "old2"):
        assert tasks[tid]["status"] == "cancelled"
        assert tasks[tid]["archive_reason"] == "stale_historical"
        assert tasks[tid]["closed_by"] == "system"
        assert tasks[tid]["archived_at"]
    # Bubble/panel activity: nothing stale left to show.
    assert store.bubble_candidates() == []
    # Persisted, not just in memory.
    raw = json.loads(
        (tmp_path / "protocol.json").read_text(encoding="utf-8"))
    assert raw["tasks"]["old1"]["status"] == "cancelled"


def test_young_historical_and_old_owned_tasks_untouched(tmp_path):
    store = _seed(tmp_path, [
        _task("young", age=600),
        _task("mine", owner="agent-a", age=7200)])
    tasks = {t["id"]: t for t in store.list_tasks()}
    assert tasks["young"]["status"] == "stale"
    assert tasks["mine"]["status"] == "stale"


def test_legacy_reconciliation_state_cleared_on_load(tmp_path):
    """Old (<=0.11.28) pending queue data loads normally: the
    reconciliation state is cleared, the log row stays, and the
    task can complete/close."""
    ex = {"id": "ex1", "outcome": "unknown",
          "verification_category": "unknown",
          "reconciliation": {"state": "needed", "reason": "x"}}
    store = _seed(tmp_path, [
        _task("pend", age=1, status="needs_reconciliation",
              executions=[ex])])
    task = store.get_task("pend")
    assert task["status"] == "active"
    assert "pending_reconciliation" not in task
    got_ex = task["executions"][0]
    assert "reconciliation" not in got_ex
    assert got_ex["id"] == "ex1"
    assert got_ex["outcome"] == "unknown"
    raw = json.loads(
        (tmp_path / "protocol.json").read_text(encoding="utf-8"))
    assert "reconciliation" not in raw["tasks"]["pend"]["executions"][0]
    assert raw["tasks"]["pend"]["status"] == "active"
    assert store.owner_close_task("pend")["status"] == "cancelled"


def test_owner_close_any_task_and_idempotent(tmp_path):
    store = _seed(tmp_path, [
        _task("hist", age=600),
        _task("other", owner="muse-1", age=600,
              status="active")])
    closed = store.owner_close_task("hist")
    assert closed["status"] == "cancelled"
    assert closed["archive_reason"] == "owner_closed"
    assert closed["closed_by"] == "owner"
    assert store.owner_close_task("other")["status"] == \
        "cancelled"
    # Closing again is a no-op, not an error.
    assert store.owner_close_task("hist")["status"] == \
        "cancelled"
    assert store.owner_close_task("missing") is None


def test_owner_close_blocked_by_open_children(tmp_path):
    store = _seed(tmp_path, [
        _task("parent", age=600, status="active"),
        _task("child", age=600, status="active",
              parent="parent")])
    with pytest.raises(HTTPException) as ei:
        store.owner_close_task("parent")
    assert ei.value.detail["code"] == "CHILD_TASKS_OPEN"


def test_panel_close_task_bridge(tmp_path, monkeypatch):
    from fastmesh1211 import desktop
    from fastmesh1211.core import settings
    _seed(tmp_path, [_task("hist", age=600)])
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    api = desktop.PanelApi.__new__(desktop.PanelApi)
    out = api.close_task("hist")
    assert out["ok"] is True
    assert out["task"]["status"] == "cancelled"
    assert all(t["status"] in ("completed", "cancelled",
                                "failed")
               for t in out["tasks"])
    assert "未收尾" in desktop.PANEL_HTML
    assert "close_task" in desktop.PANEL_HTML

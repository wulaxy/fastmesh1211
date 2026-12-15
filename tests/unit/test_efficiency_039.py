"""0.10.39 efficiency five items (design section 16):
screenshot dual tier, timeline/stats slim, snapshot on-demand,
fewer serial round trips (observe one-call + mailbox piggyback),
slim write result, activity-note deprecation."""
import inspect
import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fastmesh1211.app import create_app
from fastmesh1211.mailbox import store as mailbox_store
from fastmesh1211.protocol import store
from fastmesh1211.screenshot import resolve_screenshot_params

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


# ---------------------------------------------------------- 1. tiers
def test_screenshot_tiers_explicit_wins_crop_unchanged():
    assert resolve_screenshot_params() == (60, 960)
    assert resolve_screenshot_params("standard") == (60, 960)
    assert resolve_screenshot_params("high") == (85, None)
    # Explicit params always win over the tier, individually.
    assert resolve_screenshot_params("high", quality=70) == (70, None)
    assert resolve_screenshot_params(
        "standard", max_width=1280) == (60, 1280)
    assert resolve_screenshot_params(
        None, quality=90, max_width=1920) == (90, 1920)
    # Crop unchanged: no default resize/quality change.
    assert resolve_screenshot_params(crop=True) == (80, None)
    assert resolve_screenshot_params(
        "high", crop=True) == (80, None)
    with pytest.raises(HTTPException):
        resolve_screenshot_params("ultra")


def test_mcp_screenshot_defaults_are_tier_neutral():
    from fastmesh1211.mcp_server import (
        CORE_TOOLS,
        TOOL_DESCRIPTIONS,
        tool_functions,
    )

    seen = {}

    class Fake:
        def screenshot(self, **params):
            seen.update(params)
            return b"\xff\xd8x"

        def observe(self, **params):
            return {"ok": True}

        def __getattr__(self, name):
            return lambda *a, **kw: {}

    tools = tool_functions(Fake())
    tools["screenshot"]()
    # No explicit quality/max_width sent: server standard tier.
    assert seen["quality"] is None and seen["max_width"] is None
    assert seen["detail"] is None
    tools["screenshot"](detail="high")
    assert seen["detail"] == "high"
    assert "observe" in tools and "observe" in CORE_TOOLS  # 0.10.44 core loop
    assert "960" in TOOL_DESCRIPTIONS["screenshot"]
    assert "never chain health+snapshot" in \
        TOOL_DESCRIPTIONS["health"]


# ------------------------------------------------- 2. timeline slim
def _seed_ops(n=20):
    task = store.create_task("效率任务")
    for i in range(n):
        store.record_execution(
            task["id"] if i % 2 else None, kind="exec",
            summary=f"POST /exec -> 200 done {i}",
            outcome="done",
            evidence={"effect_status": "confirmed"},
            intent="跑命令" if i % 3 == 0 else "")
    store.record_execution(
        None, kind="gui", summary="click", outcome="unknown",
        evidence={"effect_status": "unknown"})
    return task


def test_timeline_slim_default_detail_full():
    _seed_ops()
    slim = client.get("/timeline?limit=20", headers=H)
    assert slim.status_code == 200
    body = slim.json()
    assert "operations" not in body  # no duplicated full list
    assert len(body["executions"]) == 20
    row = body["executions"][0]
    assert row["needs_reconciliation"] is True  # prominent
    for key in ("id", "agent_id", "display_name", "kind",
                "title", "status", "verification_category",
                "started_at"):
        assert key in row
    assert "evidence" not in row and "result" not in row
    assert all("operation_ids" not in s for s in body["sessions"])
    assert set(body["stats"]) == {"source", "totals"}
    slim_bytes = len(json.dumps(body, ensure_ascii=False).encode())
    # Target ~4-6KB for 20 rows (fixture rows carry task/intent;
    # sessions from earlier tests in the shared store vary).
    assert slim_bytes < 7000, slim_bytes

    full = client.get("/timeline?limit=20&detail=1",
                      headers=H).json()
    assert full["operations"] and full["executions"]
    assert "evidence" in full["executions"][0]
    assert any("operation_ids" in s for s in full["sessions"])
    assert "per_task" in full["stats"]
    full_bytes = len(json.dumps(full, ensure_ascii=False).encode())
    assert full_bytes > slim_bytes * 2


def test_sessions_and_stats_slim_vs_detail():
    _seed_ops(3)
    sessions = client.get("/protocol/sessions", headers=H).json()
    assert sessions["sessions"]
    assert all("operation_ids" not in s
               for s in sessions["sessions"])
    full_sessions = client.get(
        "/protocol/sessions?detail=1", headers=H).json()
    assert any("operation_ids" in s
               for s in full_sessions["sessions"])
    # Panel path (store direct) always full.
    assert any("operation_ids" in s for s in store.sessions(5))

    stats = client.get("/protocol/stats", headers=H).json()["stats"]
    assert "totals" in stats and "per_agent" in stats
    assert "per_task" not in stats
    assert all("instances" not in r for r in stats["per_agent"])
    full_stats = client.get(
        "/protocol/stats?detail=1", headers=H).json()["stats"]
    assert "per_task" in full_stats
    assert "per_task" in store.stats()  # panel full


# ------------------------------------------------- 3. snapshot lean
def test_snapshot_lean_defaults_and_on_demand():
    body = client.get("/snapshot", headers=H).json()
    assert body["events"]["recent"] == []  # events default 0
    assert "monitors" not in body
    if body["system"] is not None:
        assert "disks" not in body["system"]
        assert "top_processes" not in body["system"]
        assert "cpu_percent" in body["system"]
    caps = body["capabilities"]
    assert caps["intent_capabilities"]  # lanes listed, no query
    assert "condition_wait" not in caps  # compact
    assert isinstance(body["mailbox_unread"], int)
    for key in ("windows", "foreground_window", "control",
                "desktop_state", "gui_lease", "activity",
                "agent", "version"):
        assert key in body

    rich = client.get(
        "/snapshot?events=2&include=system_detail,capabilities,"
        "monitors", headers=H).json()
    if rich["system"] is not None:
        assert "disks" in rich["system"]
        assert "top_processes" in rich["system"]
    assert rich["capabilities"]["condition_wait"] is True
    assert "monitors" in rich


def test_mailbox_unread_piggyback_field_and_header():
    msg = mailbox_store.send(from_agent_id="owner",
                             to_agent_id="unit-test",
                             body="效率测试")
    try:
        resp = client.get("/snapshot", headers=H)
        assert resp.json()["mailbox_unread"] >= 1
        assert int(resp.headers["x-fastmesh-mailbox-unread"]) >= 1
        # Any authenticated response carries the header.
        resp2 = client.get("/protocol/stats", headers=H)
        assert int(resp2.headers["x-fastmesh-mailbox-unread"]) >= 1
    finally:
        mailbox_store.ack(msg["id"], "unit-test")


def test_gzip_json_over_512_and_write_injection_survives(tmp_path):
    resp = client.get("/files/list",
                      params={"path": str(tmp_path)},
                      headers={**H, "Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    # Write response >512B: gzipped on the wire, but protocol
    # injection (operation_id/slim result) must survive —
    # gzip is outermost so middleware sees plain JSON.
    target = tmp_path / ("a" * 80 + ".txt")
    r = client.post("/files/text-write",
                    json={"path": str(target), "text": "x" * 400},
                    headers={**H, "Accept-Encoding": "gzip"})
    assert r.status_code == 200, r.text
    assert r.headers.get("content-encoding") == "gzip"
    body = r.json()
    assert body["operation_id"]
    assert body["result"]["operation_id"] == body["operation_id"]
    assert "mailbox_unread" in body


def test_screenshot_path_not_gzipped():
    r = client.post("/screenshot?detail=bogus", json={},
                    headers={**H, "Accept-Encoding": "gzip"})
    assert r.status_code == 400
    assert r.headers.get("content-encoding") != "gzip"


# --------------------------------------- 4. fewer round trips / SDK
def test_client_observe_one_call_and_defaults():
    from fastmesh1211.client import FastMesh1211Client

    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    calls = []
    c.request = lambda m, p, b=None, **kw: calls.append(p) or {}
    c.observe()
    assert len(calls) == 1
    # 0.10.44: unified /observe, screenshot not default
    assert calls[0].startswith("/observe?")
    assert "screenshot_tier=none" in calls[0]
    assert "max_width" not in calls[0]
    calls.clear()
    c.observe(detail="high")
    assert "screenshot_tier=high" in calls[0]
    calls.clear()
    c.snapshot()
    assert "events=0" in calls[0] and "max_width" not in calls[0]
    calls.clear()
    c.timeline()
    assert calls[0] == "/timeline?limit=20&detail=0"
    c.stats(detail=True)
    assert calls[-1] == "/protocol/stats?detail=1"
    # activity-note path removed from SDK.
    assert not hasattr(c, "activity")
    assert "activity_note" not in inspect.signature(
        c.protocol_task).parameters


def test_client_captures_mailbox_unread_header():
    from fastmesh1211.client import FastMesh1211Client

    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    c._send_once = lambda *a, **kw: (
        200, {"x-fastmesh-mailbox-unread": "3"}, b'{"ok": true}')
    assert c.snapshot()["ok"] is True
    assert c.mailbox_unread == 3


# ------------------------------------------ slim result + deprecate
def test_write_result_slim_and_detail_full(tmp_path):
    target = tmp_path / "r.txt"
    r = client.post("/files/text-write",
                    json={"path": str(target), "text": "x"},
                    headers=H)
    body = r.json()
    assert set(body["result"]) == {
        "status", "verification_category",
        "needs_reconciliation", "operation_id"}
    # Internal evidence retained in the operation record.
    op = client.get(f"/protocol/operations/{body['operation_id']}",
                    headers=H).json()["operation"]
    assert op["result"]["goal"] == "not_assessed"
    assert op["evidence"]["effect_status"] == "confirmed"
    # Full dimensions on demand: query or header.
    r2 = client.post("/files/text-write?detail=1",
                     json={"path": str(target), "text": "y"},
                     headers=H)
    assert r2.json()["result"]["transport"] == "ok"
    assert r2.json()["result"]["task"] == "none"
    r3 = client.post("/files/text-write",
                     json={"path": str(target), "text": "z"},
                     headers={**H, "X-FastMesh-Detail": "full"})
    assert r3.json()["result"]["verification"] == "confirmed"


def test_activity_note_deprecated_but_compat():
    tid = client.post("/protocol/tasks",
                      json={"title": "旧活动汇报"},
                      headers=H).json()["task"]["id"]
    r = client.post(f"/protocol/tasks/{tid}/update",
                    json={"activity_note": "正在干活"}, headers=H)
    assert r.status_code == 200
    assert "deprecated" in r.json()
    assert r.json()["task"]["activity_note"] == "正在干活"
    r2 = client.post(f"/protocol/tasks/{tid}/update",
                     json={"title": "新标题"}, headers=H)
    assert "deprecated" not in r2.json()

"""Bubble: agent · short task · label · runtime."""
import time

import pytest

from fastmesh1211.activity import ActivityManager, format_duration


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def clean_stores():
    from fastmesh1211.intent import confirmations
    from fastmesh1211.protocol import store
    with store._lock:
        store._ensure_loaded()
        store._tasks.clear()
        store._operations.clear()
        store._save_locked()
    with confirmations._lock:
        confirmations._ensure_loaded()
        confirmations._items.clear()
        confirmations._save_locked()
    yield
    with store._lock:
        store._tasks.clear()
        store._operations.clear()
        store._save_locked()
    with confirmations._lock:
        confirmations._items.clear()
        confirmations._save_locked()


def _task(tid, *, status="active", parent=None, claimed="",
          created=None, owner="unit-test"):
    from fastmesh1211.protocol import store
    now = time.time()
    task = {
        "id": tid, "title": "秘密任务名", "status": status,
        "created_at": created or now, "updated_at": now,
        "last_activity_at": now, "parent_task_id": parent,
        "claimed_actor_id": claimed, "owner_agent_id": owner,
        "executions": [], "requires_gui": True,
    }
    with store._lock:
        store._ensure_loaded()
        store._tasks[tid] = task
        store._save_locked()
    return task


def test_format_duration_numbers_only():
    assert format_duration(0) == "00:00"
    assert format_duration(754) == "12:34"
    assert format_duration(3723) == "1:02:03"


def test_subagent_bubble_exact_example():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    mgr.begin_request("POST", "/exec", agent_name="Muse",
                      is_subagent=True)
    clock.now += 754
    display = mgr.display()
    assert display.text == "Muse · 子代理 · 12:34"
    assert display.dot == "blue"
    assert "运行中" not in display.text
    clock.now += 1
    assert mgr.display().text == "Muse · 子代理 · 12:35"


def test_subagent_count_and_no_task_intent_flags():
    _task("p1")
    _task("c1", parent="p1", created=time.time() - 754)
    _task("c2", parent="p1", created=time.time() - 60)
    mgr = ActivityManager(clock=FakeClock())
    display = mgr.display()
    assert display.label == "2个子代理"
    assert display.task == "秘密任务名"
    assert display.text.startswith(
        "单元测试 · 秘密任务名 · 2个子代理 · 12:3")
    assert "需要桌面" not in display.text


def test_priority_controlling_beats_l3_beats_subagent():
    from fastmesh1211.intent import confirmations
    _task("p1")
    _task("c1", parent="p1", created=time.time() - 300)
    confirmations.create("submit", {"x": 1},
                         agent_id="unit-test",
                         agent_display_name="单元测试")
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    display = mgr.display()
    assert display.label == "等你批准" and display.dot == "amber"
    mgr.begin_request("POST", "/gui/click", agent_name="Muse")
    clock.now += 32
    display = mgr.display()
    assert display.text == "Muse · 操作桌面 · 00:32"
    assert display.halo == "blue"


def test_anomaly_and_stale_and_idle():
    mgr = ActivityManager(clock=FakeClock())
    assert mgr.display().hidden
    _task("s1", status="stale", created=time.time() - 900)
    display = mgr.display()
    assert display.label == "状态过期" and display.dot == "grey"
    assert not display.hidden
    from fastmesh1211.protocol import store
    now = time.time()
    with store._lock:
        store._operations["op1"] = {
            "id": "op1", "agent_id": "unit-test",
            "status": "failed", "started_at": now - 65,
            "finished_at": now - 60, "title": "执行命令",
            "reconciliation": {"state": "needed"},
        }
        store._save_locked()
    display = mgr.display()
    assert display.label == "待核对" and display.dot == "red"


def test_old_stale_task_hidden():
    mgr = ActivityManager(clock=FakeClock())
    old = time.time() - 11 * 3600
    task = _task("old1", status="stale", created=old, owner="legacy")
    from fastmesh1211.protocol import store
    with store._lock:
        store._tasks["old1"]["last_activity_at"] = old
        store._tasks["old1"]["updated_at"] = old
        store._save_locked()
    assert mgr.display().hidden


def test_bubble_task_label_and_privacy():
    from fastmesh1211.activity import sanitize_bubble_task
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    mgr.begin_request(
        "POST", "/files/upload-raw", agent_name="Muse",
        task_label="上传输入法 D:\\secret\\a.apk token=abc123456")
    text = mgr.display().text
    assert "上传输入法" in text and "操作文件" in text
    assert "secret" not in text and "abc123456" not in text
    assert sanitize_bubble_task(
        "整理 https://example.com/x a@b.com 密码 hunter2") == "整理"
    assert len(sanitize_bubble_task("任" * 40)) <= 18

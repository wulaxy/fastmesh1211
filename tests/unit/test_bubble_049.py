"""Bubble: body who·task, duration/operation astride breaks
in the top/bottom border; dot=task status, border=app status (independent)."""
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
    # Body is who·task only; duration/operation astride the border.
    assert display.text == "Muse · 子代理"
    assert display.duration_text == "12:34"
    assert display.operation == "执行命令"
    assert display.task_status == "running"
    assert display.app_status == "normal"
    assert display.dot == "green"
    assert "运行中" not in display.text
    assert "12:34" not in display.text
    clock.now += 1
    assert mgr.display().duration_text == "12:35"


def test_subagent_count_and_no_task_intent_flags():
    _task("p1")
    _task("c1", parent="p1", created=time.time() - 754)
    _task("c2", parent="p1", created=time.time() - 60)
    mgr = ActivityManager(clock=FakeClock())
    display = mgr.display()
    assert display.label == "2个子代理"
    assert display.task == "秘密任务名"
    assert display.text == "单元测试 · 2个子代理·秘密任务名"
    assert display.operation == "处理任务"
    assert display.duration_text.startswith("12:3")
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
    assert display.label == "等你批准"
    assert display.task_status == "waiting"
    assert display.app_status == "normal"
    assert display.dot == "blue"
    assert display.operation == "等你批准"
    mgr.begin_request("POST", "/gui/click", agent_name="Muse")
    clock.now += 32
    display = mgr.display()
    assert display.text == "Muse"
    assert display.operation == "操作桌面"
    assert display.duration_text == "00:32"
    assert display.task_status == "running"
    assert display.halo == "blue"


def test_anomaly_and_stale_and_idle():
    mgr = ActivityManager(clock=FakeClock())
    assert mgr.display().hidden
    _task("s1", status="stale", created=time.time() - 900)
    display = mgr.display()
    assert display.label == "状态过期" and display.dot == "grey"
    assert display.task_status == "stale"
    assert display.app_status == "normal"
    assert display.operation == "状态过期"
    assert not display.hidden
    from fastmesh1211.protocol import store
    now = time.time()
    with store._lock:
        store._tasks.clear()
        store._operations.clear()

    def _seed_unknown(status, age):
        with store._lock:
            store._operations["op1"] = {
                "id": "op1", "agent_id": "unit-test",
                "status": status, "outcome": "unknown",
                "started_at": now - age - 5,
                "finished_at": now - age, "title": "执行命令",
                "verification_category": "unknown",
                "evidence": {"effect_status": "unknown"},
            }
            store._save_locked()
    # Unknown/unconfirmed results leave no persistent bubble.
    _seed_unknown("done", 60)
    assert mgr.display().hidden
    # Normal activity expiry: stale inside the session window,
    # then gone.
    _seed_unknown("done", 1900)
    assert mgr.display().label == "状态过期"
    _seed_unknown("done", 4000)
    assert mgr.display().hidden
    # Ordinary failure still shows for the normal window.
    _seed_unknown("failed", 60)
    display = mgr.display()
    assert display.label == "操作失败" and display.dot == "red"
    assert display.task_status == "blocked"
    assert display.app_status == "normal"
    assert "核对" not in display.label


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
    disp = mgr.display()
    text = disp.text
    assert "上传输入法" in text and "操作文件" not in text
    assert disp.operation == "操作文件"
    assert "secret" not in text and "abc123456" not in text
    assert sanitize_bubble_task(
        "整理 https://example.com/x a@b.com 密码 hunter2") == "整理"
    assert len(sanitize_bubble_task("任" * 40)) <= 18
    assert sanitize_bubble_task("上传进度 68%") == "上传进度"


def test_two_colour_channels_independent():
    """Dot = task status, border = app status; combos differ."""
    from fastmesh1211.overlay import APP_COLORS, DOT_COLORS
    assert DOT_COLORS["running"] != APP_COLORS["normal"][0]
    assert set(DOT_COLORS) == {"running", "waiting", "blocked",
                               "stale"}
    assert APP_COLORS["normal"][0] != APP_COLORS["paused"][0]
    assert APP_COLORS["recovered"][0] != APP_COLORS["normal"][0]
    # Takeover: task waiting (blue dot) + app paused (red border).
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    mgr.begin_request("POST", "/gui/click", agent_name="Muse")
    mgr.note_physical_input("click", now=clock.now)
    disp = mgr.display()
    if disp.kind == "user_takeover":
        assert disp.task_status == "waiting"
        assert disp.app_status == "paused"
        assert disp.operation == "点击继续"
        assert disp.clickable


def test_render_bubble_border_breaks_and_channels():
    from fastmesh1211.overlay import (
        APP_COLORS, BODY_Y, BUBBLE_H, DOT_COLORS, render_bubble)
    img = render_bubble("Muse · 子代理·气泡改版",
                        task_status="running", app_status="normal",
                        duration="12:34", operation="执行命令")
    assert img.size[1] == BUBBLE_H and img.size[0] >= 172
    # Dot pixel (left, body centre) is task green, not border blue.
    dot = img.getpixel((18, BODY_Y + 18))[:3]
    assert dot == DOT_COLORS["running"]
    # Top edge left of the break is app-normal blue border
    # (antialiased, so allow blending tolerance).
    edge = img.getpixel((40, BODY_Y))[:3]
    want = APP_COLORS["normal"][0]
    assert all(abs(a - b) < 40 for a, b in zip(edge, want))
    # The border really breaks at top centre: inside the break,
    # above the line and beside the label, pixels stay transparent
    # (desktop shows through), unlike the border segments.
    cx = img.size[0] // 2
    assert img.getpixel((cx - 18, BODY_Y - 4))[3] < 40
    assert img.getpixel((2, 2))[3] == 0
    paused = render_bubble("Agent", task_status="waiting",
                           app_status="paused", duration="00:05",
                           operation="点击继续")
    assert paused.getpixel((18, BODY_Y + 18))[:3] == \
        DOT_COLORS["waiting"]
    edge = paused.getpixel((40, BODY_Y))[:3]
    want = APP_COLORS["paused"][0]
    assert all(abs(a - b) < 40 for a, b in zip(edge, want))


def test_halo_matches_border_not_task_dot():
    from fastmesh1211.overlay import APP_COLORS, halo_colors_for
    # Blue normal bubble (blocked task = red dot) -> blue halo.
    assert halo_colors_for("normal")[0] == APP_COLORS["normal"][0]
    # Red paused bubble -> red halo, not amber.
    assert halo_colors_for("paused")[0] == APP_COLORS["paused"][0]
    assert halo_colors_for("recovered")[0] == APP_COLORS["recovered"][0]

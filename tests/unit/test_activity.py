import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from fastmesh1211 import activity
from fastmesh1211.activity import (
    ActivityManager,
    classify,
    manager,
    should_trigger_takeover,
)
from fastmesh1211.app import create_app
from fastmesh1211.client import FastMesh1211Error
from fastmesh1211.mcp_server import tool_functions
from fastmesh1211.win_input import absolute_mouse_coords

AUTH = {"X-FastMesh-Agent-Id": "unit-test"}


@pytest.fixture(autouse=True)
def clean_manager():
    manager.reset()
    manager.resume_grace = 1.0
    manager.set_takeover_enabled(True)
    from fastmesh1211.protocol import store as _pstore
    with _pstore._lock:
        _pstore._ensure_loaded(); _pstore._tasks.clear(); _pstore._operations.clear()
        _pstore._save_locked()
    yield
    manager.reset()
    manager.resume_grace = 1.0
    manager.set_takeover_enabled(True)
    from fastmesh1211.protocol import store as _pstore
    with _pstore._lock:
        _pstore._ensure_loaded(); _pstore._tasks.clear(); _pstore._operations.clear()
        _pstore._save_locked()


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


# ------------------------------------------------------------ classification

@pytest.mark.parametrize("method,path,kind,gate,gui_input", [
    ("GET", "/system", "system", False, False),
    ("POST", "/screenshot", "view", False, False),
    ("GET", "/gui/screen", "view", False, False),
    ("GET", "/gui/windows", "view", False, False),
    ("POST", "/wait", "view", False, False),
    ("GET", "/gui/elements", "view", False, False),
    ("POST", "/gui/move", "agent_takeover", True, True),
    ("POST", "/gui/click", "agent_takeover", True, True),
    ("POST", "/gui/drag", "agent_takeover", True, True),
    ("POST", "/gui/scroll", "agent_takeover", True, True),
    ("POST", "/gui/type", "agent_takeover", True, True),
    ("POST", "/gui/key", "agent_takeover", True, True),
    ("POST", "/gui/element/click", "agent_takeover", True, True),
    ("POST", "/gui/focus", "desktop", True, False),
    ("POST", "/gui/launch", "desktop", True, False),
    ("POST", "/gui/element/focus", "desktop", True, False),
    ("GET", "/gui/clipboard", "desktop", False, False),
    ("POST", "/gui/clipboard", "desktop", True, False),
    ("POST", "/exec", "exec", False, False),
    ("POST", "/exec/stream", "exec", False, False),
    ("GET", "/tasks/abc", "exec", False, False),
    ("POST", "/files/upload-raw", "file", False, False),
    ("POST", "/files/upload-archive", "file", False, False),
    ("GET", "/files/download", "file", False, False),
    ("GET", "/files/download-archive", "file", False, False),
    ("GET", "/files/list", "file", False, False),
    ("GET", "/files/stat", "file", False, False),
    ("POST", "/files/upload-session/init", "file", False, False),
    ("GET", "/files/upload-session/abc", "file", False, False),
    ("POST", "/files/upload-session/abc/chunks/0", "file", False, False),
    ("POST", "/files/upload-session/abc/complete", "file", False, False),
    ("DELETE", "/files/upload-session/abc", "file", False, False),
])
def test_classify_every_endpoint(method, path, kind, gate, gui_input):
    spec = classify(method, path, {"path": "D:\\tmp\\report.pdf"})
    assert spec is not None
    assert spec.kind == kind
    assert spec.gate is gate
    assert spec.gui_input is gui_input


@pytest.mark.parametrize("path", ["/health", "/gui/control-state",
                                  "/gui/wait-resume", "/nope"])
def test_classify_no_display(path):
    assert classify("GET", path) is None


def test_classify_file_label_has_action_and_filename():
    spec = classify("GET", "/files/download",
                    {"path": "D:\\docs\\report.pdf"})
    assert spec.label == "Agent 操作文件 · 下载 report.pdf"
    spec = classify("DELETE", "/files/upload-session/abc")
    assert "删除" in spec.label


# ------------------------------------------------------------ display logic

def test_idle_display_is_waiting():
    mgr = ActivityManager(clock=FakeClock())
    display = mgr.display()
    assert display.text == "" and display.hidden
    assert display.idle and display.halo == "none"
    assert not display.clickable


def test_display_priority_and_hold():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    view = mgr.begin_request("POST", "/screenshot")
    file_op = mgr.begin_request("GET", "/files/download",
                                {"path": "a.txt"})
    exec_op = mgr.begin_request("POST", "/exec/stream")
    click = mgr.begin_request("POST", "/gui/click")
    assert mgr.display().kind == "agent_takeover"
    assert mgr.display().halo == "blue"
    mgr.finish(click, 200)
    assert mgr.display().kind == "exec"  # in-flight beats recent hold
    mgr.finish(exec_op, 200)
    assert mgr.display().kind == "file"
    mgr.finish(file_op, 200)
    assert mgr.display().kind == "view"
    mgr.finish(view, 200)
    # Hold after completion, then back to waiting.
    assert mgr.display().kind == "view"
    clock.now += 1.6
    assert mgr.display().hidden


def test_consecutive_ops_switch_without_flicker():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    file_op = mgr.begin_request("GET", "/files/list", {"path": "D:\\"})
    mgr.finish(file_op, 200)
    view = mgr.begin_request("POST", "/screenshot")
    assert mgr.display().kind == "view"
    mgr.finish(view, 200)


def test_takeover_halo_minimum_breath_and_hold():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    click = mgr.begin_request("POST", "/gui/click")
    clock.now += 0.05  # instantaneous click
    mgr.finish(click, 200)
    clock.now += 1.1
    assert mgr.display().halo == "blue"  # still breathing/holding
    clock.now += 1.0
    assert mgr.display().hidden


def test_failed_and_unauthorized_alerts():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    op = mgr.begin_request("GET", "/files/download", {"path": "x"})
    mgr.finish(op, 404, path="/files/download")
    assert mgr.display().label == "操作失败"
    assert mgr.display().dot == "red"
    clock.now += 3
    op = mgr.begin_request("GET", "/gui/windows")
    mgr.finish(op, 401, path="/gui/windows")
    assert mgr.display().label == "未授权"
    clock.now += 3
    # Elevated-element 403 is an operation failure, not unauthorized.
    op = mgr.begin_request("GET", "/gui/elements")
    mgr.finish(op, 403, path="/gui/elements")
    assert mgr.display().label == "操作失败"


# ------------------------------------------------------------ trigger logic

def test_should_trigger_takeover_pure():
    assert should_trigger_takeover(
        "click", injected=False, session_active=True)
    assert should_trigger_takeover(
        "key", injected=False, session_active=True)
    assert should_trigger_takeover(
        "scroll", injected=False, session_active=True)
    assert not should_trigger_takeover(
        "click", injected=True, session_active=True)
    assert not should_trigger_takeover(
        "click", injected=False, session_active=False)
    assert not should_trigger_takeover(
        "move", injected=False, session_active=True, move_distance=11)
    assert should_trigger_takeover(
        "move", injected=False, session_active=True, move_distance=12)


def _start_gui_session(mgr, clock):
    op = mgr.begin_request("POST", "/gui/click")
    mgr.finish(op, 200)
    return op


def test_physical_input_only_during_gui_session():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    # User using their own computer: no lock.
    assert not mgr.note_physical_input("click", now=clock.now)
    _start_gui_session(mgr, clock)
    # Agent's own injected input: no lock.
    assert not mgr.note_physical_input(
        "click", injected=True, now=clock.now)
    assert not mgr.is_locked()
    # Small mouse drift: no lock.  Real move: lock.
    assert not mgr.note_physical_input(
        "move", x=100, y=100, now=clock.now)
    assert not mgr.note_physical_input(
        "move", x=105, y=100, now=clock.now)
    assert mgr.note_physical_input("move", x=120, y=100, now=clock.now)
    assert mgr.is_locked()
    display = mgr.display()
    assert display.text == "Agent"
    assert display.operation == "点击继续"
    assert display.task_status == "waiting"
    assert display.app_status == "paused"
    assert display.halo == "amber" and display.clickable


def test_gui_session_expires():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    _start_gui_session(mgr, clock)
    clock.now += 61
    assert not mgr.note_physical_input("key", now=clock.now)
    assert not mgr.is_locked()


def test_resume_grace_then_unlock_and_session_cleared():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    _start_gui_session(mgr, clock)
    assert mgr.note_physical_input("key", now=clock.now)
    assert mgr.request_resume(now=clock.now)
    assert mgr.display().label == "即将继续"
    assert mgr.is_locked()  # still gated during grace
    # Mouse drift during grace does not re-lock.
    assert not mgr.note_physical_input(
        "move", x=500, y=500, now=clock.now)
    clock.now += 1.1
    mgr.tick(clock.now)
    assert not mgr.is_locked()
    assert mgr.display().hidden
    # Session cleared: user's own input no longer locks.
    assert not mgr.note_physical_input("click", now=clock.now)


def test_click_during_grace_relocks():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    _start_gui_session(mgr, clock)
    mgr.note_physical_input("key", now=clock.now)
    mgr.request_resume(now=clock.now)
    assert mgr.note_physical_input("click", now=clock.now)
    assert mgr.state_name == "user_takeover"


def test_disabling_takeover_unlocks():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    _start_gui_session(mgr, clock)
    mgr.note_physical_input("key", now=clock.now)
    assert mgr.is_locked()
    mgr.set_takeover_enabled(False)
    assert not mgr.is_locked()
    _start_gui_session(mgr, clock)
    assert not mgr.note_physical_input("key", now=clock.now)


def test_wait_resume_wakes_on_resume():
    mgr = ActivityManager(resume_grace=0.05)
    op = mgr.begin_request("POST", "/gui/click")
    mgr.finish(op, 200)
    assert mgr.note_physical_input("click")
    result = {}
    waiter = threading.Thread(
        target=lambda: result.update(mgr.wait_resume(5)))
    waiter.start()
    time.sleep(0.05)
    assert mgr.request_resume()
    waiter.join(timeout=5)
    assert result["resumed"] is True
    assert "截图" in result["instruction"]


def test_wait_resume_timeout_stays_locked():
    mgr = ActivityManager()
    op = mgr.begin_request("POST", "/gui/click")
    mgr.finish(op, 200)
    mgr.note_physical_input("click")
    result = mgr.wait_resume(0.05)
    assert result["resumed"] is False
    assert result["state"] == "user_takeover"


# ------------------------------------------------------------ API gate

def _lock_global_manager():
    op = manager.begin_request("POST", "/gui/click")
    manager.finish(op, 200)
    assert manager.note_physical_input("click")
    assert manager.is_locked()


def test_api_gate_423_and_control_endpoints(tmp_path):
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    _lock_global_manager()

    # Unknown device still gets 401/403, never lock details.
    stranger = TestClient(create_app(),
                          client=("100.99.9.9", 50000))
    assert stranger.post("/gui/click",
                         json={"x": 1, "y": 1}).status_code in (401, 403)

    resp = client.post("/gui/click", json={"x": 1, "y": 1}, headers=AUTH)
    assert resp.status_code == 423
    body = resp.json()
    assert body["ok"] is False
    assert body["code"] == "USER_TAKEOVER"
    assert body["instruction"] == activity.USER_TAKEOVER_INSTRUCTION
    assert body["wait_endpoint"] == "/gui/wait-resume"
    assert resp.headers["x-fastmesh-control-state"] == "user_takeover"

    for path, payload in [
            ("/gui/move", {"x": 1, "y": 1}),
            ("/gui/type", {"text": "hi"}),
            ("/gui/key", {"keys": ["enter"]}),
            ("/gui/focus", {"title_contains": "x"}),
            ("/gui/launch", {"program": "notepad.exe"}),
            ("/gui/clipboard", {"text": "x"}),
            ("/gui/element/click", {"name": "OK"}),
            ("/gui/element/focus", {"name": "OK"})]:
        assert client.post(path, json=payload,
                           headers=AUTH).status_code == 423, path

    # Read-only / file requests still proceed, carrying the state.
    resp = client.get("/files/list", params={"path": str(tmp_path)},
                      headers=AUTH)
    assert resp.status_code == 200
    assert resp.headers["x-fastmesh-control-state"] == "user_takeover"
    resp = client.get("/gui/control-state", headers=AUTH)
    assert resp.json()["state"] == "user_takeover"
    assert resp.json()["locked"] is True
    resp = client.get("/gui/wait-resume", params={"timeout": 0},
                      headers=AUTH)
    assert resp.json()["resumed"] is False

    # Resume (bubble click equivalent) wakes waiters after grace.
    manager.resume_grace = 0.01
    assert manager.request_resume()
    resp = client.get("/gui/wait-resume", params={"timeout": 5},
                      headers=AUTH)
    assert resp.json()["resumed"] is True
    assert "截图" in resp.json()["instruction"]
    assert not manager.is_locked()


def test_health_does_not_change_display():
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    assert client.get("/health").status_code == 200
    assert manager.display().hidden


# ------------------------------------------------------------ MCP + misc

def test_mcp_surfaces_user_takeover_instruction():
    body = json.dumps({
        "ok": False, "code": "USER_TAKEOVER",
        "instruction": activity.USER_TAKEOVER_INSTRUCTION,
        "wait_endpoint": "/gui/wait-resume",
    })

    class LockedClient:
        def __getattr__(self, name):
            def call(*args, **kwargs):
                raise FastMesh1211Error(423, body)
            return call

    tools = tool_functions(LockedClient())
    result = tools["click"](1, 2)
    assert result["ok"] is False
    assert result["code"] == "USER_TAKEOVER"
    assert result["instruction"] == activity.USER_TAKEOVER_INSTRUCTION
    assert result["wait_endpoint"] == "/gui/wait-resume"


def test_absolute_mouse_coords():
    assert absolute_mouse_coords(0, 0, 0, 0, 1920, 1080) == (0, 0)
    assert absolute_mouse_coords(1919, 1079, 0, 0, 1920, 1080) == \
        (65535, 65535)
    # Secondary monitor left of primary (negative virtual origin).
    ax, ay = absolute_mouse_coords(-960, 540, -1920, 0, 3840, 1080)
    assert 16000 < ax < 17000 and 32000 < ay < 33500
    # Clamped outside.
    assert absolute_mouse_coords(99999, -5, 0, 0, 1920, 1080) == (65535, 0)


def test_badge_render_idle_semi_transparent_and_sized():
    from fastmesh1211.overlay import DOT_BLUE, _render_badge

    idle = _render_badge("Agent 等待操作", DOT_BLUE, idle=True)
    assert idle.size[0] >= 160 and idle.size[1] == 54
    assert idle.getchannel("A").getextrema()[1] < 255
    wide = _render_badge(
        "Agent 操作文件 · 上传 " + "x" * 120 + ".zip 68%",
        DOT_BLUE)
    assert wide.size[0] > idle.size[0]


def test_tray_menu_resume_item_only_when_locked():
    from fastmesh1211 import tray

    locked = tray.TrayIcon(None, "tip", lambda: True,
                           is_locked=lambda: True)
    assert (tray.ID_RESUME, "让 Agent 继续") in locked._menu_items()
    normal = tray.TrayIcon(None, "tip", lambda: True,
                           is_locked=lambda: False)
    assert all(cmd != tray.ID_RESUME for cmd, _ in normal._menu_items())


def test_overlay_prototypes_prevent_handle_overflow():
    """Regression: without argtypes, a 64-bit HINSTANCE passed to
    CreateWindowExW overflowed ctypes' default int conversion and
    the overlay thread died on the real PC."""
    import types

    from fastmesh1211.overlay import _setup_prototypes

    def fake_dll(names):
        return types.SimpleNamespace(
            **{name: (lambda *a: None) for name in names})

    user32 = fake_dll([
        "RegisterClassW", "CreateWindowExW", "DefWindowProcW",
        "ShowWindow", "DestroyWindow", "SetWindowDisplayAffinity",
        "GetDC", "ReleaseDC", "UpdateLayeredWindow", "SetWindowPos",
        "GetSystemMetrics", "PeekMessageW", "TranslateMessage",
        "DispatchMessageW", "PostMessageW",
        "MsgWaitForMultipleObjectsEx", "SetWindowsHookExW",
        "CallNextHookEx",
        "UnhookWindowsHookEx", "SetWindowLongPtrW",
        "GetWindowLongPtrW"])
    gdi32 = fake_dll(["CreateCompatibleDC", "CreateDIBSection",
                      "SelectObject", "DeleteObject", "DeleteDC"])
    kernel32 = fake_dll(["GetModuleHandleW"])
    _setup_prototypes(user32, gdi32, kernel32)
    assert len(user32.CreateWindowExW.argtypes) == 12
    assert user32.SetWindowsHookExW.argtypes[1] is not None
    assert gdi32.CreateDIBSection.argtypes


def test_badge_halo_canvas_small_and_alpha_scales():
    """Halo lives in the bubble canvas padding (~1% of the old
    full-screen ring's pixels) and breathing only scales its alpha."""
    from fastmesh1211.overlay import (
        DOT_BLUE,
        GLOW,
        GLOW_SOFT,
        PAD_X,
        PAD_Y,
        _compose_badge,
        _render_badge,
        _render_halo,
    )

    pill = _render_badge("Agent 正在接管", DOT_BLUE)
    halo = _render_halo(pill.size[0], pill.size[1], GLOW, GLOW_SOFT)
    assert halo.size == (pill.size[0] + 2 * PAD_X,
                         pill.size[1] + 2 * PAD_Y)
    assert halo.size[0] * halo.size[1] < 1920 * 1080 // 50
    dim = _compose_badge(pill, halo, 64)
    bright = _compose_badge(pill, halo, 255)
    none = _compose_badge(pill, None, 0)
    assert len(dim) == len(bright) == len(none) == \
        halo.size[0] * halo.size[1] * 4
    # Halo padding at the pill's left edge: transparent without
    # halo, lit with it, brighter at full alpha (BGRA alpha byte).
    idx = ((PAD_Y + 19) * halo.size[0] + PAD_X - 3) * 4 + 3
    assert none[idx] == 0 < dim[idx] < bright[idx]


def test_point_in_pill_halo_padding_click_through():
    from fastmesh1211.overlay import PAD_X, PAD_Y, _point_in_pill

    rect = (PAD_X, PAD_Y, 200, 54)
    assert _point_in_pill(PAD_X + 100, PAD_Y + 27, rect)
    assert not _point_in_pill(2, 2, rect)              # halo padding
    assert not _point_in_pill(PAD_X + 1, PAD_Y + 1, rect)  # round corner
    assert not _point_in_pill(PAD_X + 200, PAD_Y + 19, rect)


def test_overlay_wait_timeout_event_driven():
    from fastmesh1211.overlay import _wait_timeout_ms

    # Breathing halo: animation frame.
    assert _wait_timeout_ms(halo="blue", dot="white_red", now=100.0,
                            deadline=None, last_raise=100.0) == 16
    # Idle bubble: sleep until the 30s topmost check.
    assert _wait_timeout_ms(halo="none", dot="blue", now=100.0,
                            deadline=None, last_raise=100.0) == 30_000
    # Amber lock (clickable): messages wake it, no polling needed.
    assert _wait_timeout_ms(halo="amber", dot="amber", now=100.0,
                            deadline=None, last_raise=100.0) == 30_000
    # Display hold expiry wakes exactly then.
    assert _wait_timeout_ms(halo="red", dot="red", now=100.0,
                            deadline=102.5, last_raise=100.0) == 2500
    # Dot blink without halo wakes at the blink boundary.
    ms = _wait_timeout_ms(halo="none", dot="white_red", now=100.1,
                          deadline=None, last_raise=100.0)
    assert 0 < ms <= 450


def test_manager_changed_event_and_next_deadline():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    assert mgr.next_display_deadline() is None
    mgr.changed.clear()
    op = mgr.begin_request("POST", "/gui/click")
    assert mgr.changed.is_set()
    mgr.finish(op, 200)
    # Recent-hold expiry is the next self-driven display change.
    deadline = mgr.next_display_deadline()
    assert deadline is not None and deadline > clock.now
    clock.now += 10
    assert mgr.display().kind == "idle"
    assert mgr.next_display_deadline() is None


def test_failed_operation_red_halo():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock)
    op = mgr.begin_request("POST", "/exec")
    mgr.finish(op, 500)
    display = mgr.display()
    assert display.kind == "failed" and display.halo == "red"


# ------------------------------------------------------- resume request

def _locked_mgr(clock=None):
    clock = clock or FakeClock()
    mgr = ActivityManager(clock=clock, resume_grace=0.05)
    _start_gui_session(mgr, clock)
    assert mgr.note_physical_input("key", now=clock.now)
    return mgr, clock


def test_resume_request_pending_dedup_and_allow():
    mgr, clock = _locked_mgr()
    first = mgr.agent_request_resume("表单填好了，等你验证", now=clock.now)
    assert first["status"] == "pending"
    again = mgr.agent_request_resume("再问一次", now=clock.now)
    assert again["status"] == "pending"
    assert again["resume_request"]["reason"] == "表单填好了，等你验证"
    assert mgr.control_state()["resume_request"]["state"] == "pending"
    assert mgr.resolve_resume_request("allow", now=clock.now)
    assert mgr.state_name == "resuming"
    assert mgr.resume_request_snapshot()["state"] == "none"
    clock.now += 1.1
    mgr.tick(clock.now)
    assert not mgr.is_locked()


def test_resume_request_not_locked_and_disabled():
    mgr = ActivityManager(clock=FakeClock())
    assert mgr.agent_request_resume()["status"] == "not_locked"
    mgr, clock = _locked_mgr()
    mgr.set_resume_request_enabled(False)
    assert mgr.agent_request_resume(now=clock.now)["status"] == "disabled"
    assert mgr.resume_request_snapshot()["state"] == "none"


def test_resume_request_deny_cooldown_then_reask():
    mgr, clock = _locked_mgr()
    mgr.agent_request_resume(now=clock.now)
    assert mgr.resolve_resume_request("deny", now=clock.now)
    snap = mgr.resume_request_snapshot(clock.now)
    assert snap["state"] == "denied"
    assert snap["cooldown_remaining_seconds"] == 300.0
    blocked = mgr.agent_request_resume(now=clock.now + 10)
    assert blocked["status"] == "denied"
    clock.now += 301
    assert mgr.agent_request_resume(now=clock.now)["status"] == "pending"


def test_resume_request_dismiss_and_timeout_cooldown():
    mgr, clock = _locked_mgr()
    mgr.agent_request_resume(now=clock.now)
    assert mgr.resolve_resume_request("dismiss", now=clock.now)
    snap = mgr.resume_request_snapshot(clock.now)
    assert snap["state"] == "dismissed"
    assert snap["cooldown_remaining_seconds"] == 60.0
    # Timeout expiry behaves like dismiss.
    clock.now += 61
    mgr.agent_request_resume(now=clock.now)
    mgr._expire_resume_request(mgr._rr_generation)
    snap = mgr.resume_request_snapshot(clock.now)
    assert snap["state"] == "dismissed"
    assert snap["cooldown_remaining_seconds"] == 60.0


def test_resume_request_reason_sanitized():
    mgr, clock = _locked_mgr()
    result = mgr.agent_request_resume(
        "  <b>hi</b>\n\n" + "x" * 200, now=clock.now)
    reason = result["resume_request"]["reason"]
    assert "\n" not in reason and len(reason) <= 80


def test_wait_resume_wakes_on_deny():
    mgr = ActivityManager(resume_grace=0.05)
    op = mgr.begin_request("POST", "/gui/click")
    mgr.finish(op, 200)
    assert mgr.note_physical_input("click")
    mgr.agent_request_resume("继续吗")
    result = {}
    waiter = threading.Thread(
        target=lambda: result.update(mgr.wait_resume(5)))
    waiter.start()
    time.sleep(0.05)
    assert mgr.resolve_resume_request("deny")
    waiter.join(timeout=5)
    assert result["resumed"] is False
    assert result["outcome"] == "denied"
    assert result["resume_request"]["cooldown_remaining_seconds"] > 0


def test_bubble_resume_closes_pending_request():
    mgr, clock = _locked_mgr()
    mgr.agent_request_resume(now=clock.now)
    assert mgr.request_resume(now=clock.now)  # bubble/tray path
    assert mgr.resume_request_snapshot()["state"] == "none"


def test_dialog_hit_test():
    from fastmesh1211.overlay import (
        DIALOG_ALLOW,
        DIALOG_CLOSE,
        DIALOG_DENY,
        dialog_action_at,
    )

    def center(rect):
        return rect[0] + rect[2] // 2, rect[1] + rect[3] // 2

    assert dialog_action_at(*center(DIALOG_ALLOW)) == "allow"
    assert dialog_action_at(*center(DIALOG_DENY)) == "deny"
    assert dialog_action_at(*center(DIALOG_CLOSE)) == "dismiss"
    assert dialog_action_at(215, 60) is None


def test_api_request_resume_endpoint(tmp_path):
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    # Not locked: clear no-op; unknown device: 401/403.
    stranger = TestClient(create_app(),
                          client=("100.99.9.9", 50000))
    assert stranger.post("/gui/request-resume",
                         json={}).status_code in (401, 403)
    ok = client.post("/gui/request-resume", json={"reason": "hi"},
                     headers=AUTH)
    assert ok.status_code == 200 and ok.json()["status"] == "not_locked"
    _lock_global_manager()
    pending = client.post("/gui/request-resume",
                          json={"reason": "等你点允许"}, headers=AUTH)
    assert pending.json()["status"] == "pending"
    state = client.get("/gui/control-state", headers=AUTH).json()
    assert state["resume_request"]["state"] == "pending"
    assert state["request_endpoint"] == "/gui/request-resume"
    manager.resolve_resume_request("deny")
    waited = client.get("/gui/wait-resume?timeout=1", headers=AUTH).json()
    assert waited["outcome"] == "denied" and waited["resumed"] is False


def test_stalled_file_op_leaves_bubble():
    clock = FakeClock()
    mgr = ActivityManager(clock=clock, file_stall_seconds=120)
    op = mgr.begin_request("POST", "/files/upload-raw",
                           {"path": "a.apk"}, agent_name="A")
    assert mgr.display().operation == "操作文件"
    clock.now += 60
    mgr.update_label(op, "Agent 操作文件 · 上传 a.apk 50%")
    clock.now += 119
    assert mgr.display().operation == "操作文件"
    clock.now += 2  # >120s without chunk progress: dead request
    assert mgr.display().hidden
    mgr.update_label(op, "Agent 操作文件 · 上传 a.apk 51%")
    assert mgr.display().operation == "操作文件"  # progress revives it

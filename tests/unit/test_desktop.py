"""Desktop-shell logic tests (headless parts of control.py).

The pywebview panel and Win32 tray themselves are verified on the
real desktop; everything they rely on that can run without a
display is pinned here.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from fastmesh1211 import control
from fastmesh1211.config import Settings


def make_settings(tmp_path: Path) -> Settings:
    settings = Settings(
        host="127.0.0.1", port=18001,
        allowed_ips={"127.0.0.1"}, data_dir=tmp_path / "data",
        config_path=tmp_path / "config.json")
    settings.ensure_dirs()
    (tmp_path / "config.json").write_text(json.dumps({
        "host": "127.0.0.1", "port": 18001,
        "token": "old-token-value-1234",
        "allowed_ips": ["127.0.0.1"], "custom_key": "keep-me",
    }), encoding="utf-8")
    return settings


def test_parse_mode():
    assert control.parse_mode([]) == "window"
    assert control.parse_mode(["--tray"]) == "tray"
    assert control.parse_mode(["--service"]) == "service"
    assert control.parse_mode(["--help"]) == "help"
    assert control.parse_mode(["--version"]) == "version"
    # Service wins over tray if both are passed (shell spawns service).
    assert control.parse_mode(["--tray", "--service"]) == "service"


def test_format_uptime():
    assert control.format_uptime(None) == "—"
    assert control.format_uptime(5) == "5 秒"
    assert control.format_uptime(125) == "2 分钟"
    assert control.format_uptime(3725) == "1 小时 2 分"
    assert control.format_uptime(90061) == "1 天 1 小时"


def test_validate_allowed_ips():
    assert control.validate_allowed_ips("127.0.0.1\n100.64.0.1, 127.0.0.1") == [
        "127.0.0.1", "100.64.0.1"]
    assert control.validate_allowed_ips("") == []
    with pytest.raises(ValueError):
        control.validate_allowed_ips("not-an-ip")
    with pytest.raises(ValueError):
        control.validate_allowed_ips("999.1.1.1")


def test_state_file_roundtrip(tmp_path):
    settings = make_settings(tmp_path)
    state = control.write_state(settings)
    assert state["port"] == 18001
    loaded = control.read_state(settings)
    assert loaded["pid"] == state["pid"]
    # Clearing with a foreign pid is a no-op (another instance owns it).
    control.clear_state(settings, pid=state["pid"] + 999999)
    assert control.read_state(settings) is not None
    control.clear_state(settings, pid=state["pid"])
    assert control.read_state(settings) is None


def test_save_config_preserves_unknown_keys(tmp_path):
    settings = make_settings(tmp_path)
    control.save_allowed_ips(settings, ["127.0.0.1", "100.64.0.2"])
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert raw["allowed_ips"] == ["127.0.0.1", "100.64.0.2"]
    assert raw["custom_key"] == "keep-me"
    # Removed credential keys are dropped on save (migration).
    assert "token" not in raw
    assert settings.allowed_ips == {"127.0.0.1", "100.64.0.2"}


def test_tail_log(tmp_path):
    settings = make_settings(tmp_path)
    assert control.tail_log(settings) == "（暂无日志）"
    log = settings.log_dir / "agent.log"
    log.write_text("\n".join(f"line-{i}" for i in range(300)),
                   encoding="utf-8")
    tail = control.tail_log(settings, lines=10)
    assert tail.splitlines()[0] == "line-290"
    assert tail.splitlines()[-1] == "line-299"


def test_service_command_uses_app_shim(tmp_path):
    settings = make_settings(tmp_path)
    (tmp_path / "app.py").write_text("# shim\n", encoding="utf-8")
    cmd = control.service_command(settings)
    assert cmd[-1] == "--service"
    assert cmd[-2].endswith("app.py")


def test_autostart_action_is_tray_mode(tmp_path):
    settings = make_settings(tmp_path)
    (tmp_path / "app.py").write_text("# shim\n", encoding="utf-8")
    execute, arguments, workdir = control.autostart_action(settings)
    assert arguments.endswith("--tray")
    assert "--service" not in arguments
    assert workdir == str(tmp_path)
    assert execute  # python(w) path


def test_probe_health_down(tmp_path):
    settings = make_settings(tmp_path)
    settings.port = 1  # nothing listens there
    assert control.probe_health(settings, timeout=0.5) is False
    status = control.service_status(settings)
    assert status["running"] is False
    assert status["host"] == "127.0.0.1"


def test_probe_health_403_counts_as_running(tmp_path):
    import socket
    import threading

    settings = make_settings(tmp_path)
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    settings.port = server.getsockname()[1]

    def serve():
        conn, _ = server.accept()
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        conn.close()
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    assert control.probe_health(settings, timeout=2.0) is True


def test_autostart_script_allows_parallel_wake(tmp_path):
    settings = make_settings(tmp_path)
    (tmp_path / "app.py").write_text("# shim\n", encoding="utf-8")
    script = control.autostart_script(settings)
    assert "-MultipleInstances Parallel" in script
    assert "--tray" in script


def test_tray_menu_items_and_colours():
    """Tray menu: labels + readable explicit colours.

    Regression: classic MF_STRING menus rendered blank (white text
    on white) under the Windows 11 dark theme on the real desktop.
    """
    from fastmesh1211 import tray

    running = tray.TrayIcon(None, "tip", lambda: True)
    assert running._menu_items() == [
        (tray.ID_OPEN, "打开主窗口"),
        (tray.ID_TOGGLE, "停止服务"),
        (tray.ID_EXIT, "退出"),
    ]
    stopped = tray.TrayIcon(None, "tip", lambda: False)
    assert stopped._menu_items()[1] == (tray.ID_TOGGLE, "启动服务")
    # Owner-drawn menu paints explicit colours; text must contrast
    # with its background in both states.
    assert tray.MENU_FG != tray.MENU_BG
    assert tray.MENU_ACTIVE_FG != tray.MENU_ACTIVE_BG


def test_panel_html_icons_and_colours():
    from fastmesh1211 import desktop

    html = desktop.PANEL_HTML
    assert "__ICON_" not in html  # all Lucide placeholders replaced
    assert html.count("<svg") >= 10
    for colour in ("#f4f7fb", "#0f172a", "#64748b", "#2563eb", "#eff6ff"):
        assert colour in html
    assert "FastMesh1211" not in html  # display name is FastMesh


@pytest.mark.parametrize("name,cmdline,expected", [
    # Shipped exe: service mode only. Regression for the panel
    # stop/restart silently doing nothing (name has no "1211").
    ("FastMesh.exe", ["D:\\tool\\FastMesh\\FastMesh.exe", "--service"], True),
    ("FastMesh.exe", ["D:\\tool\\FastMesh\\FastMesh.exe", "--tray"], False),
    ("FastMesh.exe", ["D:\\tool\\FastMesh\\FastMesh.exe"], False),
    ("fastmesh1211.exe", ["fastmesh1211.exe", "--service"], True),
    ("fastmesh1211.exe", ["fastmesh1211.exe", "--tray"], False),
    # Source deployment.
    ("python.exe", ["python.exe", "app.py", "--service"], True),
    ("pythonw.exe", ["pythonw.exe", "D:\\app\\app.py", "--service"], True),
    ("python.exe", ["python.exe", "-m", "fastmesh1211", "--service"], True),
    ("python.exe", ["python.exe", "app.py"], False),
    ("python.exe", ["python.exe", "other.py", "--service"], False),
    # Unrelated processes / PID reuse must never match.
    ("notepad.exe", ["notepad.exe", "--service"], False),
    ("FastMeshHelper.exe", ["FastMeshHelper.exe", "--service"], False),
    ("", [], False),
])
def test_is_service_process(name, cmdline, expected):
    assert control._is_service_process(name, cmdline) is expected


def test_is_service_process_renamed_exe_matches_self():
    assert control._is_service_process(
        "renamed.exe", ["renamed.exe", "--service"],
        exe_path="D:\\tool\\FastMesh\\renamed.exe",
        self_exe="d:\\tool\\fastmesh\\RENAMED.EXE") is True
    assert control._is_service_process(
        "renamed.exe", ["renamed.exe", "--tray"],
        exe_path="D:\\tool\\FastMesh\\renamed.exe",
        self_exe="D:\\tool\\FastMesh\\renamed.exe") is False


def _fake_psutil(monkeypatch, terminated):
    import sys
    import types

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def children(self, recursive=True):
            return []

        def terminate(self):
            terminated.append(self.pid)

        def wait(self, timeout=None):
            return 0

        def kill(self):
            terminated.append(("kill", self.pid))

    fake = types.SimpleNamespace(Process=FakeProc)
    monkeypatch.setitem(sys.modules, "psutil", fake)


def test_stop_service_detailed_kills_fastmesh_exe(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    control.write_state(settings)
    state = control.read_state(settings)
    state["pid"] = 4242
    control.state_path(settings).write_text(
        json.dumps(state), encoding="utf-8")
    terminated = []
    _fake_psutil(monkeypatch, terminated)
    probes = iter([True, False])
    monkeypatch.setattr(control, "probe_health",
                        lambda s, timeout=2.0: next(probes, False))
    monkeypatch.setattr(control, "pid_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(control, "_looks_like_service", lambda pid: True)
    monkeypatch.setattr(control, "_pid_matches_state",
                        lambda pid, started: True)
    result = control.stop_service_detailed(settings, timeout=2)
    assert result["ok"] is True
    assert result["pid"] == 4242 and result["was_running"] is True
    assert terminated == [4242]
    assert control.read_state(settings) is None


def test_stop_service_detailed_refuses_unrelated_pid(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    control.write_state(settings)
    state = control.read_state(settings)
    state["pid"] = 4242
    control.state_path(settings).write_text(
        json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(control, "probe_health",
                        lambda s, timeout=2.0: True)
    monkeypatch.setattr(control, "pid_alive", lambda pid: True)
    monkeypatch.setattr(control, "_looks_like_service", lambda pid: False)
    result = control.stop_service_detailed(settings, timeout=0.1)
    assert result["ok"] is False
    assert result["error"]


def test_restart_aborts_when_stop_fails(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    monkeypatch.setattr(control, "service_pid", lambda s: 111)
    monkeypatch.setattr(
        control, "stop_service_detailed",
        lambda s, timeout=8.0: {"ok": False, "was_running": True,
                                "pid": 111, "error": "停止未生效"})
    spawned = []
    monkeypatch.setattr(control, "start_service",
                        lambda s: spawned.append(s))
    result = control.restart_service_detailed(settings)
    assert result["ok"] is False
    assert result["error"] == "停止未生效"
    assert spawned == []  # never spawn a second, unbindable service


def test_restart_verifies_new_pid(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    pids = iter([111, 222])
    monkeypatch.setattr(control, "service_pid", lambda s: next(pids))
    monkeypatch.setattr(
        control, "stop_service_detailed",
        lambda s, timeout=8.0: {"ok": True, "was_running": True,
                                "pid": 111, "error": None})
    monkeypatch.setattr(
        control, "start_service_detailed",
        lambda s, timeout=30.0: {"ok": True, "pid": 222, "error": None})
    result = control.restart_service_detailed(settings)
    assert result == {"ok": True, "pid": 222, "old_pid": 111,
                      "error": None}


def test_panel_api_surfaces_stop_result(monkeypatch):
    from fastmesh1211 import desktop

    api = desktop.PanelApi.__new__(desktop.PanelApi)
    api._app = type("App", (), {"invalidate_status": lambda self: None})()
    monkeypatch.setattr(
        desktop.PanelApi, "get_state",
        lambda self: {"running": True, "pid": 111})
    monkeypatch.setattr(
        desktop.control, "stop_service_detailed",
        lambda s: {"ok": False, "error": "服务仍在响应，停止未生效"})
    result = api.stop_service()
    assert result["ok"] is False
    assert "停止未生效" in result["error"]
    assert result["running"] is True


def test_panel_autostart_cached(monkeypatch):
    """get_state refresh must not spawn schtasks every 5s."""
    from fastmesh1211 import desktop

    calls = []
    monkeypatch.setattr(desktop.control, "autostart_enabled",
                        lambda: calls.append(1) or True)
    api = desktop.PanelApi.__new__(desktop.PanelApi)
    api._autostart_cache = None
    assert api._autostart() is True
    assert api._autostart() is True
    assert len(calls) == 1
    api._autostart_cache = None  # set_autostart invalidates
    assert api._autostart() is True
    assert len(calls) == 2


def test_refresh_settings_mtime_gate(monkeypatch, tmp_path):
    """Config is re-read only when the file changes on disk."""
    from fastmesh1211 import desktop

    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    loads = []

    class FakeSettings:
        host = "127.0.0.1"
        port = 8001
        allowed_ips = set()
        overlay_glow = True
        overlay_badge = True
        takeover_pause = True
        resume_request = True
        auto_update_check = True
        admission_mode = "strict"
        config_path = cfg

    monkeypatch.setattr(
        desktop, "load_settings",
        lambda: loads.append(1) or FakeSettings())
    monkeypatch.setattr(
        "fastmesh1211.config.find_config_path", lambda: cfg)
    # refresh_settings writes into the module-global settings;
    # swap in a throwaway so later tests keep the real IPs.
    monkeypatch.setattr(desktop, "settings", FakeSettings())
    app = desktop.DesktopApp.__new__(desktop.DesktopApp)
    app._config_mtime = None
    app.refresh_settings()
    app.refresh_settings()
    assert len(loads) == 1
    import os
    import time

    future = time.time() + 10
    os.utime(cfg, (future, future))
    app.refresh_settings()
    assert len(loads) == 2


def test_export_agentkit_is_secret_free(tmp_path, monkeypatch):
    """Four module kits render from one source, secret-free;
    gui kit carries no shell/fs guidance."""
    import json
    import zipfile

    from fastmesh1211 import __version__, desktop

    api = desktop.PanelApi.__new__(desktop.PanelApi)
    monkeypatch.setattr(api, "_exchange_dir",
                        lambda: tmp_path / "exchange", raising=False)
    result = api.export_agentkit()
    assert result["ok"] is True
    assert result["variants"] == ["gui", "gui-shell", "gui-fs",
                                   "full"]
    expected = {
        "gui": ("FastMesh-AgentKit-GUI.zip",
                "FastMesh-AgentKit-GUI", ["gui"]),
        "gui-shell": ("FastMesh-AgentKit-GUI+Shell.zip",
                      "FastMesh-AgentKit-GUI+Shell",
                      ["gui", "shell"]),
        "gui-fs": ("FastMesh-AgentKit-GUI+FS.zip",
                   "FastMesh-AgentKit-GUI+FS", ["gui", "fs"]),
        "full": ("FastMesh-AgentKit-Full.zip",
                 "FastMesh-AgentKit-Full",
                 ["gui", "shell", "fs"]),
    }
    skills = {}
    for key, (zip_name, folder, modules) in expected.items():
        path = tmp_path / "exchange" / zip_name
        assert str(path) in result["paths"]
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            blob = b"".join(z.read(n) for n in names)
            manifest = json.loads(z.read(f"{folder}/manifest.json"))
            skill = z.read(f"{folder}/SKILL.md").decode()
            start = z.read(f"{folder}/START-HERE.md")
        skills[key] = skill
        assert not any(n.endswith(("connection.json", ".env",
                                   "token.txt", "VARIANT.md"))
                       for n in names)
        assert b"X-FastMesh-Token" not in blob
        assert b"mailbox" not in blob.lower()
        assert manifest["name"] == folder
        assert manifest["kit"] == key
        assert manifest["modules"] == modules
        assert manifest["version"] == __version__
        assert manifest["min_service_version"] == __version__
        assert f"{folder}/cli.py" in names
        assert "device/register" in skill
        if key == "gui":
            assert len(start) + len(skill.encode()) <= 4096
            for banned in ("`exec`", "## Shell", "## Files"):
                assert banned not in skill
    assert "## Shell" in skills["gui-shell"]
    assert "## Files" not in skills["gui-shell"]
    assert "## Files" in skills["gui-fs"]
    assert "## Shell" not in skills["gui-fs"]
    # Single-kit export, official alias, unknown kit.
    one = api.export_agentkit("full")
    assert one["ok"] is True and one["variants"] == ["full"]
    assert one["path"].endswith("FastMesh-AgentKit-Full.zip")
    alias = api.export_agentkit("official")
    assert alias["ok"] is True and alias["variants"] == ["gui"]
    assert api.export_agentkit("nope")["ok"] is False
    assert "一键导出全部四版" in desktop.PANEL_HTML
    assert "导出 GUI 版" in desktop.PANEL_HTML
    assert "导出全量版" in desktop.PANEL_HTML


def test_stop_falls_back_to_port_owner(tmp_path, monkeypatch):
    """State file missing but port answers: stop the verified
    --service OwningProcess instead of stranding it."""
    settings = make_settings(tmp_path)
    terminated = []
    _fake_psutil(monkeypatch, terminated)
    probes = iter([True, False])
    monkeypatch.setattr(control, "probe_health",
                        lambda s, timeout=2.0: next(probes, False))
    monkeypatch.setattr(control, "pid_alive", lambda pid: pid == 7777)
    monkeypatch.setattr(control, "_port_owner_pids", lambda s: [7777])
    monkeypatch.setattr(control, "_looks_like_service",
                        lambda pid: pid == 7777)
    result = control.stop_service_detailed(settings, timeout=2)
    assert result["ok"] is True and result["pid"] == 7777
    assert terminated == [7777]


def test_stop_never_kills_unrelated_port_owner(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    terminated = []
    _fake_psutil(monkeypatch, terminated)
    monkeypatch.setattr(control, "probe_health",
                        lambda s, timeout=2.0: True)
    monkeypatch.setattr(control, "pid_alive", lambda pid: True)
    monkeypatch.setattr(control, "_port_owner_pids", lambda s: [8888])
    monkeypatch.setattr(control, "_looks_like_service",
                        lambda pid: False)
    result = control.stop_service_detailed(settings, timeout=0.1)
    assert result["ok"] is False and terminated == []


def test_exit_now_stops_unconditionally_and_reports_failure(monkeypatch):
    """Tray exit: stop even when probe would fail; failure is
    logged + shown, window still destroyed."""
    from fastmesh1211 import desktop

    app = desktop.DesktopApp.__new__(desktop.DesktopApp)
    app.exiting = False
    app.watchdog = control.ServiceWatchdog()
    stopped, shown, destroyed = [], [], []
    app.tray = type("Tray", (), {
        "stop": lambda self: stopped.append("tray"),
        "notify": lambda self, t, m: None})()
    app.window = type("Win", (), {
        "destroy": lambda self: destroyed.append(True)})()
    monkeypatch.setattr(
        desktop.control, "stop_service_detailed",
        lambda s: {"ok": False, "error": "服务仍在响应"})
    monkeypatch.setattr(
        desktop.DesktopApp, "_show_exit_error",
        lambda self, msg: shown.append(msg))
    app.exit_now()
    assert shown and "没停掉" in shown[0]
    assert stopped == ["tray"] and destroyed == [True]


def test_get_overview_cached_by_file_stamps(tmp_path, monkeypatch):
    from fastmesh1211 import desktop, protocol
    from fastmesh1211.core import settings
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    calls = []
    original = protocol.ProtocolStore

    class CountingStore(original):
        def __init__(self, *a, **kw):
            calls.append(1)
            super().__init__(*a, **kw)

    monkeypatch.setattr(protocol, "ProtocolStore", CountingStore)
    api = desktop.PanelApi.__new__(desktop.PanelApi)
    first = api.get_overview()
    assert calls and first["badges"]["timeline"] == 0
    count = len(calls)
    second = api.get_overview()
    assert second is first and len(calls) == count
    (tmp_path / "protocol.json").write_text(
        '{"tasks":{},"operations":{}}', encoding="utf-8")
    third = api.get_overview()
    assert third is not first and len(calls) > count
    assert "const active=(document.querySelector('.page.active')" \
        in desktop.PANEL_HTML

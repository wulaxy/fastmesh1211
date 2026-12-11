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
        host="127.0.0.1", port=18001, token="old-token-value-1234",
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


def test_mask_token():
    assert control.mask_token("") == "（未生成）"
    assert control.mask_token("short") == "••••••••"
    masked = control.mask_token("abcdefgh12345678")
    assert masked.startswith("abcd") and masked.endswith("5678")
    assert "efgh1234" not in masked


def test_format_uptime():
    assert control.format_uptime(None) == "—"
    assert control.format_uptime(5) == "5 秒"
    assert control.format_uptime(125) == "2 分 5 秒"
    assert control.format_uptime(3725) == "1 小时 2 分 5 秒"
    assert control.format_uptime(90061) == "1 天 1 小时 1 分"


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
    assert settings.allowed_ips == {"127.0.0.1", "100.64.0.2"}


def test_regenerate_token_persists_everywhere(tmp_path):
    settings = make_settings(tmp_path)
    new = control.regenerate_token(settings)
    assert new and new != "old-token-value-1234"
    assert settings.token == new
    assert settings.token_file.read_text(encoding="utf-8").strip() == new
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert raw["token"] == new
    assert raw["custom_key"] == "keep-me"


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


def test_probe_health_403_counts_as_running(tmp_path, monkeypatch):
    import urllib.error

    settings = make_settings(tmp_path)

    def forbidden(url, timeout=None):
        raise urllib.error.HTTPError(url, 403, "forbidden", None, None)

    monkeypatch.setattr(control.urllib.request, "urlopen", forbidden)
    assert control.probe_health(settings) is True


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
    for colour in ("#f8fafc", "#0f172a", "#64748b", "#2563eb", "#eff6ff"):
        assert colour in html
    assert "FastMesh1211" not in html  # display name is FastMesh

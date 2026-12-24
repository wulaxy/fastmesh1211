"""0.11.0 panel batch: operation detail, listeners auto-update,
timeline filters/cleanup, renames, about page, sidebar version,
detail-settings switches. No owner-reconcile UI remains."""
import time

from fastmesh1211.desktop import PANEL_HTML, PanelApi
from fastmesh1211.protocol import (
    ProtocolStore, operation_target, redact_target_text)


def test_operation_target_whitelist_and_redaction():
    assert operation_target(
        "/exec", {"command": "git status"}) == "git status"
    out = operation_target(
        "/exec", {"command": "curl -H 'Authorization: Bearer abcdefgh12345678'"})
    assert "abcdefgh12345678" not in out
    out = operation_target(
        "/exec", {"command": "set TOKEN=supersecretvalue && run"})
    assert "supersecretvalue" not in out
    assert operation_target(
        "/files/text-write", {"path": "D:/A/x.txt",
                              "content": "secret body"}) == "D:/A/x.txt"
    # Typed text: length only, never the content.
    out = operation_target("/gui/type", {"text": "my password here"})
    assert out == "16 个字"
    assert operation_target(
        "/gui/launch", {"app": "notepad"}) == "notepad"
    assert redact_target_text("word " * 80).endswith("…")


def test_unknown_operation_cleanup_has_no_queue(tmp_path):
    store = ProtocolStore(data_dir=tmp_path)
    old = time.time() - 90000
    done = store.begin_operation(
        None, kind="exec", summary="POST /exec", path="/exec",
        agent_id="agent-a", target="old cmd", started_at=old)
    store.finish_operation(done["id"], outcome="done",
                           finished_at=old + 1)
    unknown = store.begin_operation(
        None, kind="exec", summary="POST /exec", path="/exec",
        agent_id="agent-a", target="stuck cmd", started_at=old)
    store.finish_operation(unknown["id"], outcome="unknown",
                           finished_at=old + 1)
    assert not hasattr(store, "pending_reconciliation")
    assert store.get_operation(unknown["id"])["status"] == "unknown"
    result = store.delete_operations_before(time.time() - 3600)
    assert result == {"deleted": 2, "skipped": 0}
    assert store.get_operation(done["id"]) is None
    assert store.get_operation(unknown["id"]) is None


def test_panel_cleanup_is_panel_only(tmp_path, monkeypatch):
    from fastmesh1211 import desktop
    monkeypatch.setattr(desktop.settings, "data_dir", tmp_path)
    api = PanelApi(None)
    out = api.cleanup_timeline(3600)
    assert out["ok"] is True and out["deleted"] == 0
    assert api.cleanup_timeline("nope")["ok"] is False


def test_listeners_events_top_no_refresh_auto():
    page = PANEL_HTML.split('id="page-listeners"')[1] \
        .split('id="page-settings"')[0]
    assert page.index("最近事件") < page.index("adapter-list")
    assert "刷新" not in page
    assert "自动更新" in page
    assert "active==='page-listeners'" in PANEL_HTML


def test_timeline_filters_split_and_cleanup_ui():
    for text in ('data-f="failed"', 'data-f="approve"',
                 "删除旧记录", "1 小时前",
                 "24 小时前", "7 天前", "cleanupTimeline"):
        assert text in PANEL_HTML
    for gone in ("失败与待核对", 'data-f="recon"', "待核对",
                 "确认生效", "作废", "需要你核对"):
        assert gone not in PANEL_HTML


def test_renames_and_detail_settings_switches():
    assert "接入 Agent" in PANEL_HTML
    assert "Agent 与接入" not in PANEL_HTML
    assert "详细设置" in PANEL_HTML
    assert "身份卡" not in PANEL_HTML
    for text in ("能做什么", "cap-row", "ds-group",
                 "到期（不填 = 不过期）"):
        assert text in PANEL_HTML


def test_overview_has_no_reconcile_card():
    for gone in ("需要你核对", "确认生效", "作废",
                 "reconcileExec", "reconcile_count"):
        assert gone not in PANEL_HTML
    assert not hasattr(PanelApi, "reconcile_execution")


def test_exchange_dir_settings_and_exposure(tmp_path, monkeypatch):
    from fastmesh1211 import desktop
    from fastmesh1211.config import current_exchange_dir
    monkeypatch.setattr(desktop.settings, "data_dir", tmp_path)
    monkeypatch.setattr(desktop.settings, "config_path",
                        tmp_path / "config.json")
    api = PanelApi(None)
    target = tmp_path / "shared"
    out = api.save_exchange_dir(str(target))
    assert out["ok"] is True and target.is_dir()
    assert str(current_exchange_dir(desktop.settings)) == \
        str(target)
    assert api.save_exchange_dir("")["ok"] is False
    assert api.save_exchange_dir("relative/path")["ok"] is False
    for text in ("共享文件夹", "选择文件夹", "exchange-dir"):
        assert text in PANEL_HTML

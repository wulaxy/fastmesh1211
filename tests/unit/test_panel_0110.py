"""0.11.0 panel batch: reconcile detail, mailbox compose,
listeners auto-update, timeline filters/cleanup, renames,
about page, sidebar version, detail-settings switches."""
import time

from fastmesh1211.desktop import (
    PANEL_HTML, PanelApi, reconcile_reason_human, reconcile_row)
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


def test_reconcile_row_says_who_what_why():
    row = reconcile_row({
        "id": "x1", "owner_display_name": "Muse",
        "title": "执行命令", "target": "git push",
        "started_at": 123, "outcome": "unknown",
        "reconciliation": {"state": "needed",
                           "reason": "execution unknown"},
        "evidence": {"effect_status": "not_requested"}})
    assert row["agent"] == "Muse"
    assert row["target"] == "git push"
    assert "中断" in row["reason"]
    assert "对不上" in reconcile_reason_human({
        "evidence": {"effect_status": "violated"},
        "reconciliation": {"reason": "verification violated"}})


def test_pending_reconciliation_all_and_cleanup(tmp_path):
    store = ProtocolStore(data_dir=tmp_path)
    old = time.time() - 90000
    op = store.begin_operation(
        None, kind="exec", summary="POST /exec", path="/exec",
        agent_id="agent-a", target="old cmd", started_at=old)
    store.finish_operation(op["id"], outcome="done",
                           finished_at=old + 1)
    recon = store.begin_operation(
        None, kind="exec", summary="POST /exec", path="/exec",
        agent_id="agent-a", target="stuck cmd", started_at=old)
    store.finish_operation(recon["id"], outcome="unknown",
                           finished_at=old + 1)
    pending = store.pending_reconciliation()
    assert [p["id"] for p in pending] == [recon["id"]]
    assert pending[0]["target"] == "stuck cmd"
    result = store.delete_operations_before(time.time() - 3600)
    assert result == {"deleted": 1, "skipped": 1}
    # Pending survives cleanup; done old record is gone.
    assert [p["id"] for p in store.pending_reconciliation()] == \
        [recon["id"]]
    assert store.get_operation(op["id"]) is None


def test_panel_cleanup_is_panel_only(tmp_path, monkeypatch):
    from fastmesh1211 import desktop
    monkeypatch.setattr(desktop.settings, "data_dir", tmp_path)
    api = PanelApi(None)
    out = api.cleanup_timeline(3600)
    assert out["ok"] is True and out["deleted"] == 0
    assert api.cleanup_timeline("nope")["ok"] is False


def test_mailbox_compose_keys_and_default_all():
    assert "Enter 换行 · Shift+Enter 发送" in PANEL_HTML
    assert "event.shiftKey&&!event.isComposing" in PANEL_HTML
    assert "'<option value=\"all\">全部</option>'" in PANEL_HTML
    # all option comes before per-agent options (the default).
    assert PANEL_HTML.index('value="all">全部') < \
        PANEL_HTML.index("r.agents.map")


def test_listeners_events_top_no_refresh_auto():
    page = PANEL_HTML.split('id="page-listeners"')[1] \
        .split('id="page-settings"')[0]
    assert page.index("最近事件") < page.index("adapter-list")
    assert "刷新" not in page
    assert "自动更新" in page
    assert "page-listeners').classList.contains('active')" in \
        PANEL_HTML


def test_timeline_filters_split_and_cleanup_ui():
    for text in ('data-f="failed"', 'data-f="recon"',
                 'data-f="approve"', "删除旧记录", "1 小时前",
                 "24 小时前", "7 天前", "cleanupTimeline"):
        assert text in PANEL_HTML
    assert "失败与待核对" not in PANEL_HTML


def test_renames_and_detail_settings_switches():
    assert "接入 Agent" in PANEL_HTML
    assert "Agent 与接入" not in PANEL_HTML
    assert "详细设置" in PANEL_HTML
    assert "身份卡" not in PANEL_HTML
    for text in ("能做什么", "cap-row", "ds-group",
                 "到期（不填 = 不过期）"):
        assert text in PANEL_HTML


def test_overview_reconcile_consequence_copy():
    for text in ("目标：", "旧记录没存下具体内容",
                 "两个都不撤销、也不重做"):
        assert text in PANEL_HTML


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

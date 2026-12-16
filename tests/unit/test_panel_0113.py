"""0.11.3 panel deletes: timeline select/clear, mailbox
preview+detail+delete, listener events delete, log clear,
richer about. Deletes are panel-bridge only."""
import json
import time

from fastmesh1211 import events
from fastmesh1211.desktop import PANEL_HTML, PanelApi, dedupe_events
from fastmesh1211.mailbox import MailboxStore
from fastmesh1211.protocol import ProtocolStore


def _op(store, title, outcome="done"):
    op = store.begin_operation(
        None, kind="exec", summary=title, path="/exec",
        agent_id="agent-a", target=title, started_at=time.time())
    store.finish_operation(op["id"], outcome=outcome,
                           finished_at=time.time())
    return op


def test_timeline_delete_selected_and_clear_keeps_recon(tmp_path):
    store = ProtocolStore(data_dir=tmp_path)
    a = _op(store, "a")
    b = _op(store, "b")
    recon = _op(store, "stuck", outcome="unknown")
    out = store.delete_operations([a["id"], recon["id"]])
    assert out == {"deleted": 1, "skipped": 1}
    assert store.get_operation(a["id"]) is None
    assert store.get_operation(b["id"]) is not None
    out = store.delete_operations(clear_all=True)
    assert out == {"deleted": 1, "skipped": 1}
    assert store.get_operation(b["id"]) is None
    assert store.get_operation(recon["id"]) is not None


def test_mailbox_delete(tmp_path):
    store = MailboxStore(data_dir=tmp_path)
    m1 = store.send(from_agent_id="agent-a", to_agent_id="muse-1",
                    msg_type="note", body="one")
    m2 = store.send(from_agent_id="agent-a", to_agent_id="muse-1",
                    msg_type="note", body="two")
    assert store.delete_messages([m1["id"]]) == 1
    assert store.delete_messages(["nope"]) == 0
    assert [m["id"] for m in store.list_all()] == [m2["id"]]


def test_events_delete_and_bus_reload(tmp_path):
    bus = events.EventBus(data_dir=tmp_path)
    e1 = bus.ingest({"source": "trae", "type": "trae.task_stop"})
    e2 = bus.ingest({"source": "trae", "type": "trae.task_stop"})
    assert events.delete_events(tmp_path, [e1["id"]]) == 1
    # Bus notices the external rewrite; deleted stays deleted.
    assert [e["id"] for e in bus.query()] == [e2["id"]]
    assert events.delete_events(tmp_path, clear_all=True) == 1
    assert bus.query() == []
    assert events.read_recent(tmp_path) == []


def test_dedupe_events_carries_ids():
    rows = dedupe_events([
        {"id": 1, "label": "Trae 任务完成", "folder": "x"},
        {"id": 2, "label": "Trae 任务完成", "folder": "x"}])
    assert rows[0]["count"] == 2 and rows[0]["ids"] == [1, 2]


def test_panel_delete_bridges(tmp_path, monkeypatch):
    from fastmesh1211 import desktop
    monkeypatch.setattr(desktop.settings, "data_dir", tmp_path)
    monkeypatch.setattr(desktop.settings, "log_dir", tmp_path)
    api = PanelApi(None)
    assert api.delete_timeline([], clear_all=True)["ok"] is True
    assert api.delete_mail([])["deleted"] == 0
    assert api.delete_events([], clear_all=True)["deleted"] == 0
    log = tmp_path / "agent.log"
    log.write_text("hello\n", encoding="utf-8")
    assert api.clear_logs()["cleared"] == 1
    assert log.read_text(encoding="utf-8") == ""


def test_panel_delete_ui_and_about():
    for text in ("删除选中", "清空全部", "tlSelectAll",
                 "openMailDetail", "mail-detail", "deleteMailSelected",
                 "clearEvents", "deleteEvents", "清空日志",
                 "clearLogs", "-webkit-line-clamp:2",
                 "wulaxy、Muse Agent（Muse，模型 Muse Spark）", "许可证", "MIT"):
        assert text in PANEL_HTML, text
    # Time-range cleanup stays as an option, not the only way.
    assert "cleanupTimeline" in PANEL_HTML
    assert "删除旧记录" in PANEL_HTML

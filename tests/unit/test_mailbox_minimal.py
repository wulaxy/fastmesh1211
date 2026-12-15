"""0.10.42 mailbox minimal set: send/receive two daily actions,
ack_ids on receive, type/task_id optional, old ack deprecated
but working, owner md export snapshot (non-authoritative,
redacted), panel mailbox entry (filter + export)."""
import pytest
from test_multi_agent import AgentRouter, _bind

from fastmesh1211 import agents as agents_mod
from fastmesh1211 import mailbox as mailbox_mod
from fastmesh1211.agents import AgentStore
from fastmesh1211.core import settings
from fastmesh1211.desktop import PANEL_HTML, PanelApi
from fastmesh1211.mailbox import MailboxStore, export_markdown


@pytest.fixture()
def http_env(tmp_path, monkeypatch):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("agent-a", "Muse", "operate")
    store.create_agent("muse-1", "大肥鱼", "operate")
    _bind(store, "agent-a", "muse-1")
    tok_x, tok_m = "agent-a", "muse-1"
    monkeypatch.setattr(agents_mod.agent_store, "_dir", tmp_path)
    monkeypatch.setattr(agents_mod.agent_store, "_loaded", False)
    monkeypatch.setattr(agents_mod.presence_store, "_dir", tmp_path)
    monkeypatch.setattr(agents_mod.presence_store, "_loaded", False)
    from fastmesh1211 import protocol as protocol_mod
    monkeypatch.setattr(protocol_mod.store, "_dir", tmp_path)
    monkeypatch.setattr(protocol_mod.store, "_loaded", False)
    monkeypatch.setattr(mailbox_mod.store, "_dir", tmp_path)
    monkeypatch.setattr(mailbox_mod.store, "_loaded", False)
    monkeypatch.setattr(mailbox_mod.store, "_messages", [])
    old_mode = settings.admission_mode
    settings.admission_mode = "strict"
    client = AgentRouter()
    client.register("agent-a")
    client.register("muse-1")
    yield client, tok_x, tok_m
    settings.admission_mode = old_mode


def _h(agent_id):
    return {"_agent": agent_id}


def test_send_defaults_and_receive_ack_ids(http_env):
    client, tok_x, tok_m = http_env
    # type/task_id omitted -> note, no penalty
    r = client.post("/mailbox/messages",
                    json={"to_agent_id": "muse-1", "body": "第一条"},
                    headers=_h(tok_x))
    assert r.status_code == 200, r.text
    msg = r.json()["message"]
    assert msg["type"] == "note" and msg["task_id"] is None
    # empty type also defaults
    r = client.post("/mailbox/messages",
                    json={"to_agent_id": "muse-1", "type": "",
                          "body": "第二条"},
                    headers=_h(tok_x))
    msg2 = r.json()["message"]
    assert msg2["type"] == "note"
    # receive alone marks nothing read (crash-safe)
    out = client.post("/mailbox/receive", json={},
                      headers=_h(tok_m)).json()
    assert out["unread"] == 2
    assert {m["id"] for m in out["messages"]} == {msg["id"],
                                                  msg2["id"]}
    out = client.post("/mailbox/receive",
                      json={"unread_only": True},
                      headers=_h(tok_m)).json()
    assert out["unread"] == 2  # still unread after fetching
    # next receive ack_ids confirms previous batch + returns inbox
    out = client.post(
        "/mailbox/receive",
        json={"ack_ids": [msg["id"], msg2["id"], "ghost-id"],
              "unread_only": True},
        headers=_h(tok_m)).json()
    assert set(out["acked"]) == {msg["id"], msg2["id"]}
    assert out["ack_skipped"] == ["ghost-id"]
    assert out["messages"] == [] and out["unread"] == 0
    # sender cannot ack mail addressed to someone else
    r = client.post("/mailbox/messages",
                    json={"to_agent_id": "muse-1", "body": "第三条"},
                    headers=_h(tok_x))
    msg3 = r.json()["message"]
    out = client.post("/mailbox/receive",
                      json={"ack_ids": [msg3["id"]]},
                      headers=_h(tok_x)).json()
    assert out["acked"] == [] and out["ack_skipped"] == [msg3["id"]]
    # old ack endpoint still works, marked deprecated
    r = client.post(f"/mailbox/messages/{msg3['id']}/ack", json={},
                    headers=_h(tok_m))
    assert r.status_code == 200
    assert r.json()["deprecated"] is True
    assert r.json()["message"]["status"] == "acked"


def test_export_markdown_snapshot_redacted(tmp_path):
    store = MailboxStore(data_dir=tmp_path)
    store.send(from_agent_id="agent-a", to_agent_id="muse-1",
               body="正常留言")
    store.send(from_agent_id="muse-1", to_agent_id="agent-a",
               body="token=supersecretvalue123 别外传")
    text = export_markdown(list(reversed(store.list_all())),
                           exported_at=0)
    assert "非权威快照" in text and "导出时间" in text
    assert "正常留言" in text
    assert "supersecretvalue123" not in text
    assert "[已打码]" in text
    # body lines are quoted: a body heading cannot forge structure
    store.send(from_agent_id="agent-a", to_agent_id="muse-1",
               body="# 伪造标题")
    text = export_markdown(store.list_all(), exported_at=0)
    assert "> # 伪造标题" in text


def test_panel_mailbox_entry_and_export(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    store = MailboxStore(data_dir=tmp_path)
    store.send(from_agent_id="agent-a", to_agent_id="muse-1",
               body="面板导出测试")
    api = PanelApi.__new__(PanelApi)
    api._app = object()  # no window -> Desktop fallback path
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    monkeypatch.setattr(
        "fastmesh1211.desktop.Path.home",
        classmethod(lambda cls: tmp_path))
    out = api.export_mailbox_md()
    assert out["ok"] is True and out["count"] == 1
    from pathlib import Path
    saved = Path(out["path"])
    assert saved.parent == desktop and saved.suffix == ".md"
    assert "面板导出测试" in saved.read_text(encoding="utf-8")
    # panel entry: filter + export + count, human labels
    for needle in ("只看未读", "导出 md 快照", "mail-count",
                   "exportMailboxMd", "setMailFilter"):
        assert needle in PANEL_HTML

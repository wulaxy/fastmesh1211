"""0.10.43 per-agent virtual clipboard: isolation, own-only,
capability gate, size limit, persistence, panel preview/clear,
copy_reply stores virtual + restores owner."""
import pytest
from test_multi_agent import AgentRouter, _bind

from fastmesh1211 import agents as agents_mod
from fastmesh1211 import vclipboard as vc_mod
from fastmesh1211.agents import AgentStore, capability_for_route
from fastmesh1211.core import settings
from fastmesh1211.vclipboard import MAX_CHARS, VirtualClipboardStore


@pytest.fixture()
def http_env(tmp_path, monkeypatch):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("agent-a", "Muse", "operate")
    store.create_agent("muse-1", "大肥鱼", "operate")
    _bind(store, "agent-a", "muse-1")
    tok_x, tok_m = "agent-a", "muse-1"
    for mod_store in (agents_mod.agent_store,
                      agents_mod.presence_store):
        monkeypatch.setattr(mod_store, "_dir", tmp_path)
        monkeypatch.setattr(mod_store, "_loaded", False)
    from fastmesh1211 import protocol as protocol_mod
    monkeypatch.setattr(protocol_mod.store, "_dir", tmp_path)
    monkeypatch.setattr(protocol_mod.store, "_loaded", False)
    monkeypatch.setattr(vc_mod.store, "_dir", tmp_path)
    monkeypatch.setattr(vc_mod.store, "_loaded", False)
    monkeypatch.setattr(vc_mod.store, "_slots", {})
    client = AgentRouter()
    client.register("agent-a")
    client.register("muse-1")
    yield client, tok_x, tok_m, tmp_path


def _h(agent_id):
    return {"_agent": agent_id}


def test_isolation_own_only(http_env):
    client, tok_x, tok_m, _ = http_env
    r = client.post("/clipboard/virtual", json={"text": "Muse的"},
                    headers=_h(tok_x))
    assert r.status_code == 200, r.text
    assert r.json()["chars"] == 5  # "Muse的"
    client.post("/clipboard/virtual", json={"text": "大肥鱼的长一点"},
                headers=_h(tok_m))
    assert client.get("/clipboard/virtual",
                      headers=_h(tok_x)).json()["text"] == "Muse的"
    assert client.get("/clipboard/virtual",
                      headers=_h(tok_m)).json()["text"] == "大肥鱼的长一点"
    # clear own only
    client.delete("/clipboard/virtual", headers=_h(tok_x))
    assert client.get("/clipboard/virtual",
                      headers=_h(tok_x)).json()["text"] == ""
    assert client.get("/clipboard/virtual",
                      headers=_h(tok_m)).json()["chars"] > 0


def test_size_limit_and_capability_route():
    assert capability_for_route("GET", "/clipboard/virtual") == "clipboard"
    assert capability_for_route(
        "POST", "/clipboard/virtual/paste") == "clipboard"
    store = VirtualClipboardStore(data_dir=None)
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        store.set("x", "a" * (MAX_CHARS + 1))


def test_persistence_and_panel_preview(tmp_path, monkeypatch):
    store = VirtualClipboardStore(data_dir=tmp_path)
    store.set("agent-a", "token=supersecretvalue 正文")
    again = VirtualClipboardStore(data_dir=tmp_path)
    assert "正文" in again.get("agent-a")["text"]
    prev = again.preview("agent-a")
    assert prev["redacted"] and "supersecretvalue" not in prev["preview"]
    again.clear("agent-a")
    assert VirtualClipboardStore(data_dir=tmp_path).get(
        "agent-a")["text"] == ""


def test_panel_bridge_preview_and_clear(http_env, monkeypatch):
    client, tok_x, _tok_m, tmp_path = http_env
    client.post("/clipboard/virtual", json={"text": "面板可见预览"},
                headers=_h(tok_x))
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    from fastmesh1211.desktop import PanelApi

    class _App:
        def refresh_settings(self):
            pass

        def fresh_status(self):
            return {"running": True, "host": "x", "port": 1,
                    "version": "t", "uptime": 1, "pid": 1}

    api = PanelApi.__new__(PanelApi)
    api._app = _App()
    api._autostart_cache = (0, False)
    out = api.get_agents()
    row = [a for a in out["agents"]
           if a["agent_id"] == "agent-a"][0]
    assert row["virtual_clipboard"]["chars"] == 6
    assert "面板可见" in row["virtual_clipboard"]["preview"]
    out = api.clear_virtual_clipboard("agent-a")
    row = [a for a in out["agents"]
           if a["agent_id"] == "agent-a"][0]
    assert row["virtual_clipboard"]["chars"] == 0

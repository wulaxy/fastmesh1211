"""Identity card (rename, capability checkboxes enforced
before execution, expiry, IP binding) over device-bound
identities."""
import time

import pytest
from fastapi import HTTPException
from test_multi_agent import AGENT_IPS, AgentRouter, _bind

from fastmesh1211 import agents as agents_mod
from fastmesh1211.agents import (
    AgentStore,
    Identity,
    capability_for_route,
    default_capabilities,
)
from fastmesh1211.core import settings
from fastmesh1211.protocol import ProtocolStore


@pytest.fixture()
def registry(tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("agent-a", "Muse", "operate")
    store.create_agent("muse-1", "agent-b", "operate")
    store.create_agent("watcher", "观察者", "readonly")
    _bind(store, "agent-a", "muse-1", "watcher")
    return store, "agent-a", "muse-1", "watcher"


@pytest.fixture()
def http_env(tmp_path, monkeypatch, registry):
    store, tok_x, tok_m, tok_r = registry
    monkeypatch.setattr(agents_mod.agent_store, "_dir", tmp_path)
    monkeypatch.setattr(agents_mod.agent_store, "_loaded", False)
    monkeypatch.setattr(agents_mod.presence_store, "_dir", tmp_path)
    monkeypatch.setattr(agents_mod.presence_store, "_loaded", False)
    from fastmesh1211 import protocol as protocol_mod
    monkeypatch.setattr(protocol_mod.store, "_dir", tmp_path)
    monkeypatch.setattr(protocol_mod.store, "_loaded", False)
    client = AgentRouter()
    for agent_id in ("agent-a", "muse-1", "watcher"):
        client.register(agent_id)
    yield client, tok_x, tok_m, tok_r, store


def _h(agent_id, task=None):
    headers = {"_agent": agent_id}
    if task:
        headers["X-FastMesh-Task"] = task
    return headers


# ---------------------------------------------------------- identity
def test_capability_defaults_preserve_tiers(registry):
    store, tok_x, _tok_m, tok_r = registry
    xq = store.authenticate_device(AGENT_IPS[tok_x])
    assert all(xq.capabilities.values())  # operate: all on
    watcher = store.authenticate_device(AGENT_IPS[tok_r])
    assert watcher.capabilities == default_capabilities("readonly")
    assert watcher.has("file_read") and watcher.has("intent_l1")
    assert not watcher.has("exec") and not watcher.has("desktop_gui")
    assert not watcher.has("l3_request")
    # unknown device never authenticates
    assert store.authenticate_device("100.99.9.9") is None


def test_rename_reflected_everywhere(registry, tmp_path):
    store, tok_x, _m, _r = registry
    protocol = ProtocolStore(data_dir=tmp_path)
    protocol.agent_store = store
    task = protocol.create_task("任务", owner_agent_id="agent-a",
                                owner_display_name="Muse")
    store.update_agent("agent-a", display_name="Muse")
    assert store.authenticate_device(
        AGENT_IPS[tok_x]).display_name == "Muse"
    # bubble/timeline source: task public view resolves live name
    assert protocol.get_task(task["id"])["owner_display_name"] \
        == "Muse"
    assert protocol.active_task()["owner_display_name"] == "Muse"


def test_expiry_and_ip_binding(registry):
    store, tok_x, tok_m, _r = registry
    past = time.time() - 10
    store.update_agent("agent-a", expires_at=past)
    assert store.authenticate_device(AGENT_IPS[tok_x]) is None
    store.update_agent("agent-a", expires_at=None)
    assert store.authenticate_device(AGENT_IPS[tok_x]) is not None
    # identity-card IP binding on top of the device binding:
    # only the listed source passes
    store.update_agent("agent-a", allowed_ips=["10.0.0.9"])
    assert store.authenticate_device(AGENT_IPS[tok_x]) is None
    store.bind_device("10.0.0.9", "agent-a")
    assert store.authenticate_device("10.0.0.9") is not None
    store.update_agent("agent-a", allowed_ips=[])
    assert store.authenticate_device(AGENT_IPS[tok_m]) is not None


def test_capability_route_mapping():
    assert capability_for_route("POST", "/exec") == "exec"
    assert capability_for_route("POST", "/gui/click") == "desktop_gui"
    assert capability_for_route("GET", "/gui/clipboard") == "clipboard"
    assert capability_for_route("GET", "/files/text-read") == "file_read"
    assert capability_for_route("POST", "/files/text-write") \
        == "file_write"
    assert capability_for_route("POST", "/events/adapters/x/enable") \
        == "agent_admin"
    assert capability_for_route("GET", "/snapshot") is None


def test_delete_agent(registry):
    store, tok_x, _m, _r = registry
    store.create_agent("throwaway", "临时", "operate")
    store.bind_device("100.99.1.9", "throwaway")
    assert store.authenticate_device("100.99.1.9") is not None
    assert store.delete_agent("throwaway")
    assert store.authenticate_device("100.99.1.9") is None
    assert store.authenticate_device(AGENT_IPS[tok_x]) is not None


# ---------------------------------------------------------- capability HTTP
def test_http_capability_deny_before_execution(http_env):
    client, tok_x, _m, _r, store = http_env
    # throwaway agent without exec/file_write
    store.create_agent("limited", "受限", "operate")
    caps = default_capabilities("operate")
    caps["exec"] = False
    caps["file_write"] = False
    caps["file_read"] = False
    store.update_agent("limited", capabilities=caps)
    store.bind_device(AGENT_IPS["limited"], "limited")
    client.register("limited")
    tok_l = "limited"
    task = client.post("/protocol/tasks", json={"title": "活"},
                       headers=_h(tok_l)).json()["task"]
    r = client.post("/exec", json={"program": "cmd.exe"},
                    headers=_h(tok_l, task=task["id"]))
    assert r.status_code == 403
    assert r.json()["code"] == "CAPABILITY_DENIED"
    assert r.json()["capability"] == "exec"
    r = client.get("/files/text-read?path=C:/tmp/x.txt",
                   headers=_h(tok_l))
    assert r.status_code == 403
    assert r.json()["capability"] == "file_read"
    # observation still allowed
    r = client.get("/snapshot", headers=_h(tok_l))
    assert r.status_code == 200
    me = client.get("/agents/me", headers=_h(tok_l)).json()
    assert me["agent"]["capabilities"]["exec"] is False
    # re-grant: capability check passes (exec may fail on this OS,
    # but not with CAPABILITY_DENIED)
    caps["exec"] = True
    store.update_agent("limited", capabilities=caps)
    r = client.post("/exec", json={"program": "cmd.exe"},
                    headers=_h(tok_l, task=task["id"]))
    assert r.json().get("code") != "CAPABILITY_DENIED"
    # defaults for the real agents unchanged
    me = client.get("/agents/me", headers=_h(tok_x)).json()
    assert all(me["agent"]["capabilities"].values())
    store.delete_agent("limited")
    assert client.get("/agents/me",
                      headers=_h(tok_l)).status_code in (401, 403)

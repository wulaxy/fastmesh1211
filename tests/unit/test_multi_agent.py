"""Multi-agent: device-bound identities, task ownership, GUI
lease arbitration, presence facts, per-agent stats, readonly
tier, L3 bound to agent+task. Unknown devices get nothing."""
import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fastmesh1211 import agents as agents_mod
from fastmesh1211.activity import ActivityManager
from fastmesh1211.agents import (
    AgentStore,
    GuiLease,
    Identity,
    PresenceStore,
    agent_summaries,
)
from fastmesh1211.app import create_app
from fastmesh1211.core import settings
from fastmesh1211.intent import ConfirmationStore, _confirmation_gate
from fastmesh1211.protocol import ProtocolStore

# Each agent gets its own bound overlay source IP; _h(agent)
# routes the call through that agent's TestClient (identity is
# the device binding, headers carry no credential).
AGENT_IPS = {"agent-a": "100.99.1.1", "muse-1": "100.99.1.2",
             "watcher": "100.99.1.3", "limited": "100.99.1.4"}


class AgentRouter:
    def __init__(self):
        self.clients = {}

    def register(self, agent_id):
        self.clients[agent_id] = TestClient(
            create_app(), client=(AGENT_IPS[agent_id], 50000))

    def _call(self, method, url, **kw):
        headers = dict(kw.pop("headers", {}) or {})
        agent = headers.pop("_agent")
        return self.clients[agent].request(
            method, url, headers=headers, **kw)

    def get(self, url, **kw):
        return self._call("GET", url, **kw)

    def post(self, url, **kw):
        return self._call("POST", url, **kw)

    def delete(self, url, **kw):
        return self._call("DELETE", url, **kw)


def _bind(store, *agent_ids):
    for agent_id in agent_ids:
        store.bind_device(AGENT_IPS[agent_id], agent_id, agent_id)


@pytest.fixture()
def registry(tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("agent-a", "Muse", "operate")
    store.create_agent("muse-1", "大肥鱼", "operate")
    _bind(store, "agent-a", "muse-1")
    return store, "agent-a", "muse-1"


def test_device_identity_and_no_secrets(registry, tmp_path):
    store, tok_x, tok_m = registry
    raw = (tmp_path / "agents.json").read_text(encoding="utf-8")
    assert "tokens" not in raw and "hash" not in raw
    ident = store.authenticate_device(AGENT_IPS["agent-a"])
    assert ident.agent_id == "agent-a" and ident.tier == "operate"
    assert ident.auth_method == "device"
    assert store.authenticate_device(
        AGENT_IPS["muse-1"]).display_name == "大肥鱼"
    # unknown / public sources never authenticate
    assert store.authenticate_device("100.99.9.9") is None
    assert store.authenticate_device("203.0.113.9") is None
    assert "hash" not in json.dumps(store.list_agents())


def test_revoke_and_rebind(registry):
    store, tok_x, tok_m = registry
    store.revoke_agent("muse-1")
    assert store.authenticate_device(AGENT_IPS["muse-1"]) is None
    assert store.authenticate_device(
        AGENT_IPS["agent-a"]).agent_id == "agent-a"
    # re-approval in the panel re-enables + rebinds
    store.bind_device(AGENT_IPS["muse-1"], "muse-1")
    assert store.authenticate_device(
        AGENT_IPS["muse-1"]).agent_id == "muse-1"
    # unbind alone also cuts access immediately
    assert store.unbind_device(AGENT_IPS["agent-a"])
    assert store.authenticate_device(AGENT_IPS["agent-a"]) is None


def test_registry_migration_strips_credential_fields(tmp_path):
    (tmp_path / "agents.json").write_text(json.dumps({
        "agents": {"agent-a": {
            "agent_id": "agent-a", "display_name": "Muse",
            "tier": "operate", "enabled": True,
            "tokens": [{"token_id": "x", "hash": "y"}]}},
        "legacy": {"revoked": True},
        "audit": [],
        "device_bindings": {"100.99.1.1": {
            "agent_id": "agent-a", "device_name": "muse"}},
        "device_rejected": {},
    }), encoding="utf-8")
    store = AgentStore(data_dir=tmp_path)
    assert store.authenticate_device("100.99.1.1").agent_id \
        == "agent-a"
    store.update_agent("agent-a", display_name="Muse")
    raw = (tmp_path / "agents.json").read_text(encoding="utf-8")
    assert "tokens" not in raw and "legacy" not in raw
    assert "device_bindings" in raw


def test_task_ownership(registry, tmp_path):
    store, tok_x, tok_m = registry
    protocol = ProtocolStore(data_dir=tmp_path)
    protocol.agent_store = store
    xq = store.authenticate_device(AGENT_IPS[tok_x])
    mf = store.authenticate_device(AGENT_IPS[tok_m])
    task = protocol.create_task("Muse的任务", owner_agent_id="agent-a",
                                owner_display_name="Muse")
    assert task["owner_agent_id"] == "agent-a"
    assert task["auth_principal"] == "agent-a"
    # other agent: read ok, advance rejected with clear code
    assert protocol.get_task(task["id"])["title"] == "Muse的任务"
    with pytest.raises(HTTPException) as ei:
        protocol.owned_task(task["id"], mf)
    assert ei.value.status_code == 403
    assert ei.value.detail["code"] == "TASK_NOT_OWNED"
    assert ei.value.detail["owner_display_name"] == "Muse"
    assert ei.value.detail["do_not_retry"] is True
    assert protocol.owned_task(task["id"], xq)["id"] == task["id"]
    # claimed impersonation of another registered agent is flagged
    fake = protocol.create_task("冒充", claimed_actor_id="muse-1",
                                owner_agent_id="agent-a")
    assert fake["claimed_mismatch"] is True
    sub = protocol.create_task("子任务", claimed_actor_id="sub-1",
                               owner_agent_id="agent-a")
    assert sub["claimed_mismatch"] is False


def test_gui_lease_arbitration_and_idle():
    now = [1000.0]
    lease = GuiLease(idle_seconds=300, clock=lambda: now[0])
    xq = Identity("agent-a", "Muse")
    mf = Identity("muse-1", "大肥鱼")
    granted, holder = lease.acquire(xq, "t1", "任务一")
    assert granted and holder["holder_agent_id"] == "agent-a"
    # other agent conflicts with holder facts
    granted, holder = lease.acquire(mf, "t2", "任务二")
    assert not granted
    assert holder["holder_display_name"] == "Muse"
    assert holder["holder_task_title"] == "任务一"
    # same agent re-enters freely (refresh)
    now[0] += 200
    granted, _ = lease.acquire(xq, "t1", "任务一")
    assert granted
    # idle 5 min auto-release, then the other agent can take it
    now[0] += 301
    granted, holder = lease.acquire(mf, "t2", "任务二")
    assert granted and holder["holder_agent_id"] == "muse-1"
    # cannot release someone else's lease; owner takeover clears
    assert lease.release(agent_id="agent-a") is False
    assert lease.release(reason="owner_takeover") is True
    assert lease.current() is None


def test_takeover_revokes_lease():
    mgr = ActivityManager()
    xq = Identity("agent-a", "Muse")
    granted, _ = agents_mod.gui_lease.acquire(xq, "t", "任务")
    assert granted
    # simulate agent GUI session then physical input
    from fastmesh1211.activity import classify
    mgr.begin(classify("POST", "/gui/click"))
    assert mgr.note_physical_input("click", injected=False) is True
    assert agents_mod.gui_lease.current() is None


def test_presence_facts_and_summaries(registry, tmp_path):
    store, tok_x, _ = registry
    presence = PresenceStore(data_dir=tmp_path)
    ident = store.authenticate_device(AGENT_IPS[tok_x])
    presence.touch(ident)
    summary = agent_summaries(store, presence, tasks=[
        {"id": "t1", "title": "进行中", "status": "active",
         "owner_agent_id": "agent-a"}], lease=None)
    xq = [a for a in summary["agents"]
          if a["agent_id"] == "agent-a"][0]
    mf = [a for a in summary["agents"]
          if a["agent_id"] == "muse-1"][0]
    assert xq["last_seen_age_seconds"] is not None
    assert xq["current_task"]["title"] == "进行中"
    assert mf["last_seen_at"] is None  # 尚未连接, not "offline"
    assert "online" not in json.dumps(summary)


def test_stats_per_agent(tmp_path):
    protocol = ProtocolStore(data_dir=tmp_path)
    t = protocol.create_task("x", owner_agent_id="agent-a")
    protocol.record_execution(t["id"], kind="exec", summary="e",
                              outcome="failed", agent_id="agent-a")
    protocol.record_execution(None, kind="file", summary="r",
                              outcome="rejected",
                              rejected_unregistered=True,
                              agent_id="muse-1")
    protocol.record_execution(None, kind="exec", summary="old",
                              outcome="done")  # history bucket
    per = {r["agent_id"]: r for r in protocol.stats()["per_agent"]}
    assert per["agent-a"]["failed"] == 1
    assert per["muse-1"]["rejected_unregistered"] == 1
    assert per["legacy"]["executions"] == 1


def test_l3_confirmation_bound_to_agent_and_task(tmp_path):
    store = ConfirmationStore(data_dir=tmp_path)
    params = {"element": {"name": "发送"}}
    item = store.create("activate_element", params, task_id="t1",
                        agent_id="agent-a",
                        agent_display_name="Muse")
    assert item["agent_display_name"] == "Muse"
    store.decide(item["id"], True)
    xq = Identity("agent-a", "Muse")
    mf = Identity("muse-1", "大肥鱼")
    ok = _confirmation_gate("activate_element", params, item["id"],
                            [], identity=xq, task_id="t1",
                            store=store)
    assert ok["status"] == "approved"
    with pytest.raises(HTTPException) as ei:
        _confirmation_gate("activate_element", params, item["id"],
                           [], identity=mf, task_id="t1",
                           store=store)
    assert ei.value.detail["code"] == "CONFIRMATION_AGENT_MISMATCH"
    with pytest.raises(HTTPException) as ei:
        _confirmation_gate("activate_element", params, item["id"],
                           [], identity=xq, task_id="other",
                           store=store)
    assert ei.value.detail["code"] == "CONFIRMATION_TASK_MISMATCH"


@pytest.fixture()
def http_agents(tmp_path, monkeypatch):
    """Live app with three device-bound agents, isolated data."""
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("agent-a", "Muse", "operate")
    store.create_agent("muse-1", "大肥鱼", "operate")
    store.create_agent("watcher", "观察者", "readonly")
    _bind(store, "agent-a", "muse-1", "watcher")
    monkeypatch.setattr(agents_mod.agent_store, "_dir", tmp_path)
    monkeypatch.setattr(agents_mod.agent_store, "_loaded", False)
    monkeypatch.setattr(agents_mod.presence_store, "_dir", tmp_path)
    monkeypatch.setattr(agents_mod.presence_store, "_loaded", False)
    from fastmesh1211 import protocol as protocol_mod
    monkeypatch.setattr(protocol_mod.store, "_dir", tmp_path)
    monkeypatch.setattr(protocol_mod.store, "_loaded", False)
    old_mode = settings.admission_mode
    settings.admission_mode = "strict"
    client = AgentRouter()
    for agent_id in ("agent-a", "muse-1", "watcher"):
        client.register(agent_id)
    yield client, "agent-a", "muse-1", "watcher"
    settings.admission_mode = old_mode


def _h(agent_id, task=None, agent=None):
    headers = {"_agent": agent_id}
    if task:
        headers["X-FastMesh-Task"] = task
    if agent:
        headers["X-FastMesh-Agent-Id"] = agent
    return headers


def test_http_identity_ownership_lease_readonly(http_agents):
    client, tok_x, tok_m, tok_r = http_agents
    # identity from the device binding
    me = client.get("/agents/me", headers=_h(tok_x)).json()
    assert me["agent"]["agent_id"] == "agent-a"
    assert me["agent"]["auth_method"] == "device"
    me = client.get("/agents/me", headers=_h(tok_m)).json()
    assert me["agent"]["display_name"] == "大肥鱼"
    # unknown device: zero access
    stranger = TestClient(create_app(),
                          client=("100.99.9.9", 50000))
    assert stranger.get("/agents/me").status_code in (401, 403)
    assert stranger.get("/snapshot").status_code in (401, 403)
    # mismatched configured identity rejected
    r = client.get("/agents/me", headers=_h(tok_x, agent="muse-1"))
    assert r.status_code == 403
    assert r.json()["code"] == "AGENT_IDENTITY_MISMATCH"
    # task ownership over HTTP
    task = client.post("/protocol/tasks", json={"title": "Muse任务"},
                       headers=_h(tok_x)).json()["task"]
    assert task["owner_agent_id"] == "agent-a"
    r = client.post(f"/protocol/tasks/{task['id']}/complete",
                    json={}, headers=_h(tok_m))
    assert r.status_code == 403
    assert r.json()["code"] == "TASK_NOT_OWNED"
    # write under another agent's task rejected before execution
    r = client.post("/files/text-write",
                    json={"path": "C:/tmp/x.txt", "text": "hi"},
                    headers=_h(tok_m, task=task["id"]))
    assert r.status_code == 403
    assert r.json()["code"] == "TASK_NOT_OWNED"
    # readonly cannot write even with own task
    rtask = client.post("/protocol/tasks", json={"title": "只读"},
                        headers=_h(tok_r)).json()["task"]
    r = client.post("/exec", json={"program": "cmd.exe"},
                    headers=_h(tok_r, task=rtask["id"]))
    assert r.status_code == 403
    assert r.json()["code"] == "READONLY_AGENT"
    # GUI lease: agent-a drives, muse-1 gets holder-named 409
    r = client.post("/gui/move", json={"x": 1, "y": 1},
                    headers=_h(tok_x, task=task["id"]))
    assert r.status_code in (200, 500)  # no real desktop in tests
    lease = client.get("/gui/lease", headers=_h(tok_m)).json()
    if lease["gui_lease"]:
        assert lease["gui_lease"]["holder_agent_id"] == "agent-a"
        mtask = client.post("/protocol/tasks",
                            json={"title": "大肥鱼任务"},
                            headers=_h(tok_m)).json()["task"]
        r = client.post("/gui/move", json={"x": 2, "y": 2},
                        headers=_h(tok_m, task=mtask["id"]))
        assert r.status_code == 409
        body = r.json()
        assert body["code"] == "GUI_BUSY"
        assert body["holder_agent_id"] == "agent-a"
        assert body["holder_display_name"] == "Muse"
        assert body["do_not_retry"] is True
        # release own lease, then muse-1 can drive
        client.post("/gui/lease/release", json={},
                    headers=_h(tok_x))
        assert client.get("/gui/lease",
                          headers=_h(tok_m)).json()["gui_lease"] \
            is None

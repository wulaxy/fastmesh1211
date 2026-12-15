"""0.10.34 multi-agent MVP: per-agent tokens (hash-only), task
ownership, GUI lease arbitration, presence facts, per-agent
stats, readonly tier, L3 bound to agent+task, legacy transition."""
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


@pytest.fixture()
def registry(tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("agent-a", "Muse", "operate")
    store.create_agent("muse-1", "大肥鱼", "operate")
    _, tok_x = store.issue_token("agent-a")
    _, tok_m = store.issue_token("muse-1")
    return store, tok_x, tok_m


def test_tokens_hash_only_and_identity(registry, tmp_path):
    store, tok_x, tok_m = registry
    assert tok_x.startswith("fm_agent-a_")
    assert tok_m.startswith("fm_muse-1_")
    raw = (tmp_path / "agents.json").read_text(encoding="utf-8")
    assert tok_x not in raw and tok_m not in raw  # hashes only
    ident = store.authenticate(tok_x, legacy_plaintext="shared")
    assert ident.agent_id == "agent-a" and ident.tier == "operate"
    assert store.authenticate(tok_m).display_name == "大肥鱼"
    assert store.authenticate("fm_agent-a_wrong") is None
    # public view carries no hash
    assert "hash" not in json.dumps(store.list_agents())


def test_legacy_dual_accept_hash_and_revoke(registry):
    store, tok_x, _ = registry
    legacy = store.authenticate("shared-secret",
                                legacy_plaintext="shared-secret")
    assert legacy.agent_id == "legacy" and legacy.legacy
    # migrate to hash-only: plaintext no longer needed server-side
    store.set_legacy_hash("shared-secret")
    assert store.authenticate("shared-secret").agent_id == "legacy"
    store.revoke_legacy()
    assert store.authenticate("shared-secret",
                              legacy_plaintext="shared-secret") is None
    # per-agent token unaffected by legacy revoke
    assert store.authenticate(tok_x).agent_id == "agent-a"


def test_revoke_and_rotate(registry):
    store, tok_x, tok_m = registry
    store.revoke_agent("muse-1")
    assert store.authenticate(tok_m) is None
    assert store.authenticate(tok_x).agent_id == "agent-a"
    # rotate re-issues (owner action) and re-enables
    _meta, tok_m2 = store.issue_token("muse-1")
    assert tok_m2 != tok_m
    assert store.authenticate(tok_m2).agent_id == "muse-1"
    assert store.authenticate(tok_m) is None  # old stays revoked
    # single-token revoke
    meta, tok_x2 = store.issue_token("agent-a")
    assert store.revoke_token("agent-a", meta["token_id"])
    assert store.authenticate(tok_x2) is None
    assert store.authenticate(tok_x).agent_id == "agent-a"


def test_task_ownership(registry, tmp_path):
    store, tok_x, tok_m = registry
    protocol = ProtocolStore(data_dir=tmp_path)
    protocol.agent_store = store
    xq = store.authenticate(tok_x)
    mf = store.authenticate(tok_m)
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
    ident = store.authenticate(tok_x)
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
    assert xq["tokens"][0]["last_used_at"] is not None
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
                              outcome="done")  # legacy bucket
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
    """Live app with two agents + legacy, isolated data dir."""
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("agent-a", "Muse", "operate")
    store.create_agent("muse-1", "大肥鱼", "operate")
    store.create_agent("watcher", "观察者", "readonly")
    _, tok_x = store.issue_token("agent-a")
    _, tok_m = store.issue_token("muse-1")
    _, tok_r = store.issue_token("watcher")
    monkeypatch.setattr(agents_mod.agent_store, "_dir", tmp_path)
    monkeypatch.setattr(agents_mod.agent_store, "_loaded", False)
    monkeypatch.setattr(agents_mod.presence_store, "_dir", tmp_path)
    monkeypatch.setattr(agents_mod.presence_store, "_loaded", False)
    from fastmesh1211 import protocol as protocol_mod
    monkeypatch.setattr(protocol_mod.store, "_dir", tmp_path)
    monkeypatch.setattr(protocol_mod.store, "_loaded", False)
    old_mode = settings.admission_mode
    settings.admission_mode = "strict"
    client = TestClient(create_app())
    yield client, tok_x, tok_m, tok_r
    settings.admission_mode = old_mode


def _h(token, task=None, agent=None):
    headers = {"X-FastMesh-Token": token}
    if task:
        headers["X-FastMesh-Task"] = task
    if agent:
        headers["X-FastMesh-Agent-Id"] = agent
    return headers


def test_http_identity_ownership_lease_readonly(http_agents):
    client, tok_x, tok_m, tok_r = http_agents
    # identity from token; legacy shared token still works
    me = client.get("/agents/me", headers=_h(tok_x)).json()
    assert me["agent"]["agent_id"] == "agent-a"
    me = client.get("/agents/me", headers=_h(tok_m)).json()
    assert me["agent"]["display_name"] == "大肥鱼"
    me = client.get("/agents/me",
                    headers=_h("unit-test-token")).json()
    assert me["agent"]["agent_id"] == "legacy"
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

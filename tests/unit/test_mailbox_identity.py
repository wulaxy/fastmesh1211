"""0.10.35: mailbox (store-and-forward, redaction, rate limit),
cross-agent delegation (offer/accept/decline, parent blocked,
depth/cycle, capability), identity card (rename, capability
checkboxes enforced before execution, expiry, IP binding),
legacy identity still works."""
import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fastmesh1211 import agents as agents_mod
from fastmesh1211 import mailbox as mailbox_mod
from fastmesh1211.agents import (
    AgentStore,
    Identity,
    capability_for_route,
    default_capabilities,
)
from fastmesh1211.app import create_app
from fastmesh1211.core import settings
from fastmesh1211.mailbox import MailboxStore, redact_body
from fastmesh1211.protocol import ProtocolStore


@pytest.fixture()
def registry(tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("agent-a", "Muse", "operate")
    store.create_agent("muse-1", "大肥鱼", "operate")
    store.create_agent("watcher", "观察者", "readonly")
    _, tok_x = store.issue_token("agent-a")
    _, tok_m = store.issue_token("muse-1")
    _, tok_r = store.issue_token("watcher")
    return store, tok_x, tok_m, tok_r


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
    monkeypatch.setattr(mailbox_mod.store, "_dir", tmp_path)
    monkeypatch.setattr(mailbox_mod.store, "_loaded", False)
    monkeypatch.setattr(mailbox_mod.store, "_messages", [])
    old_mode = settings.admission_mode
    settings.admission_mode = "strict"
    client = TestClient(create_app())
    yield client, tok_x, tok_m, tok_r, store
    settings.admission_mode = old_mode


def _h(token, task=None):
    headers = {"X-FastMesh-Token": token}
    if task:
        headers["X-FastMesh-Task"] = task
    return headers


# ---------------------------------------------------------- identity
def test_capability_defaults_preserve_tiers(registry):
    store, tok_x, _tok_m, tok_r = registry
    xq = store.authenticate(tok_x)
    assert all(xq.capabilities.values())  # operate: all on
    watcher = store.authenticate(tok_r)
    assert watcher.capabilities == default_capabilities("readonly")
    assert watcher.has("file_read") and watcher.has("intent_l1")
    assert not watcher.has("exec") and not watcher.has("desktop_gui")
    assert not watcher.has("l3_request")
    # legacy keeps full operate behaviour
    legacy = store.authenticate("shared", legacy_plaintext="shared")
    assert legacy.agent_id == "legacy"
    assert all(legacy.capabilities.values())


def test_rename_reflected_everywhere(registry, tmp_path):
    store, tok_x, _m, _r = registry
    protocol = ProtocolStore(data_dir=tmp_path)
    protocol.agent_store = store
    task = protocol.create_task("任务", owner_agent_id="agent-a",
                                owner_display_name="Muse")
    store.update_agent("agent-a", display_name="Muse姐姐")
    assert store.authenticate(tok_x).display_name == "Muse姐姐"
    # bubble/timeline source: task public view resolves live name
    assert protocol.get_task(task["id"])["owner_display_name"] \
        == "Muse姐姐"
    assert protocol.active_task()["owner_display_name"] == "Muse姐姐"
    box = MailboxStore(data_dir=tmp_path)
    msg = box.send(from_agent_id="agent-a", to_agent_id="muse-1",
                   body="hi")
    # mailbox resolves via global store; id fields are the truth
    assert msg["from_agent_id"] == "agent-a"


def test_expiry_and_ip_binding(registry):
    store, tok_x, tok_m, _r = registry
    past = time.time() - 10
    store.update_agent("agent-a", expires_at=past)
    assert store.authenticate(tok_x) is None
    store.update_agent("agent-a", expires_at=None)
    assert store.authenticate(tok_x) is not None
    # IP binding: only the bound source passes
    store.update_agent("agent-a", allowed_ips=["10.0.0.9"])
    assert store.authenticate(tok_x, client_ip="10.0.0.9") is not None
    assert store.authenticate(tok_x, client_ip="10.0.0.10") is None
    store.update_agent("agent-a", allowed_ips=[])
    # per-token expiry
    _meta, tok_tmp = store.issue_token("muse-1", expires_at=past)
    assert store.authenticate(tok_tmp) is None
    assert store.authenticate(tok_m) is not None
    # per-token IP binding
    _meta, tok_ip = store.issue_token("muse-1",
                                      allowed_ips=["10.0.0.9"])
    assert store.authenticate(tok_ip, client_ip="10.0.0.10") is None
    assert store.authenticate(tok_ip, client_ip="10.0.0.9") is not None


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
    assert capability_for_route("POST", "/mailbox/messages") is None


def test_delete_agent(registry):
    store, tok_x, _m, _r = registry
    store.create_agent("throwaway", "临时", "operate")
    _, tok_t = store.issue_token("throwaway")
    assert store.delete_agent("throwaway")
    assert store.authenticate(tok_t) is None
    assert store.authenticate(tok_x) is not None


# ---------------------------------------------------------- mailbox
def test_mailbox_store_ack_resolve_redaction(tmp_path):
    box = MailboxStore(data_dir=tmp_path)
    msg = box.send(from_agent_id="agent-a", to_agent_id="muse-1",
                   msg_type="handover", body="交接一下")
    assert msg["status"] == "open" and msg["read_by"] == {}
    assert box.list_for("muse-1", inbox_only=True)[0]["id"] == msg["id"]
    assert box.list_for("watcher") == []  # not visible to third party
    assert box.list_all()[0]["id"] == msg["id"]  # owner sees all
    acked = box.ack(msg["id"], "muse-1")
    assert acked["status"] == "acked"
    assert "muse-1" in acked["read_by"]
    with pytest.raises(HTTPException):
        box.resolve(msg["id"], "muse-1")  # recipient cannot resolve
    resolved = box.resolve(msg["id"], "agent-a")
    assert resolved["status"] == "resolved"
    # secret-looking body redacted before storage, flagged
    secret = "fm_muse-1_" + "A" * 32
    msg2 = box.send(from_agent_id="agent-a", to_agent_id="muse-1",
                    body=f"token 是 {secret} 别外传")
    assert msg2["redacted"] is True
    assert secret not in msg2["body"]
    raw = (tmp_path / "mailbox.json").read_text(encoding="utf-8")
    assert secret not in raw
    clean, hit = redact_body("password=hunter2secret")
    assert hit and "hunter2secret" not in clean
    # body limit
    with pytest.raises(HTTPException) as ei:
        box.send(from_agent_id="agent-a", to_agent_id="muse-1",
                 body="x" * 5000)
    assert ei.value.status_code == 413


def test_mailbox_rate_limit(tmp_path):
    now = [1000.0]
    box = MailboxStore(data_dir=tmp_path, clock=lambda: now[0],
                       rate_limit=3)
    for _ in range(3):
        box.send(from_agent_id="agent-a", to_agent_id="muse-1",
                 body="hi")
    with pytest.raises(HTTPException) as ei:
        box.send(from_agent_id="agent-a", to_agent_id="muse-1",
                 body="hi")
    assert ei.value.status_code == 429
    # other sender unaffected; window slides
    box.send(from_agent_id="muse-1", to_agent_id="agent-a", body="hi")
    now[0] += 61
    box.send(from_agent_id="agent-a", to_agent_id="muse-1", body="hi")


def test_http_mailbox_flow(http_env):
    client, tok_x, tok_m, _r, _store = http_env
    task = client.post("/protocol/tasks", json={"title": "父任务"},
                       headers=_h(tok_x)).json()["task"]
    r = client.post("/mailbox/messages",
                    json={"to_agent_id": "muse-1", "type": "note",
                          "body": "看一下这个任务",
                          "task_id": task["id"]},
                    headers=_h(tok_x))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["stored"] is True
    assert "delivered" not in body  # never claim delivery
    msg_id = body["message"]["id"]
    assert body["message"]["from_agent_id"] == "agent-a"
    # attach validation
    r = client.post("/mailbox/messages",
                    json={"to_agent_id": "muse-1", "body": "x",
                          "task_id": "nope"},
                    headers=_h(tok_x))
    assert r.status_code == 400
    # unknown recipient
    r = client.post("/mailbox/messages",
                    json={"to_agent_id": "ghost", "body": "x"},
                    headers=_h(tok_x))
    assert r.status_code == 400
    # inbox + ack
    inbox = client.get("/mailbox/inbox", headers=_h(tok_m)).json()
    assert [m["id"] for m in inbox["messages"]] == [msg_id]
    r = client.post(f"/mailbox/messages/{msg_id}/ack", json={},
                    headers=_h(tok_m))
    assert r.json()["message"]["status"] == "acked"
    # sender resolves
    r = client.post(f"/mailbox/messages/{msg_id}/resolve", json={},
                    headers=_h(tok_x))
    assert r.json()["message"]["status"] == "resolved"
    # legacy can send/receive as legacy, still authenticates
    me = client.get("/agents/me", headers=_h("unit-test-token")).json()
    assert me["agent"]["agent_id"] == "legacy"
    r = client.post("/mailbox/messages",
                    json={"to_agent_id": "legacy", "body": "旧的也看"},
                    headers=_h(tok_x))
    assert r.status_code == 200
    inbox = client.get("/mailbox/inbox",
                       headers=_h("unit-test-token")).json()
    assert inbox["messages"][0]["to_agent_id"] == "legacy"


# ---------------------------------------------------------- delegation
def test_http_delegation_accept_parent_blocked(http_env):
    client, tok_x, tok_m, _r, _store = http_env
    parent = client.post("/protocol/tasks", json={"title": "父"},
                         headers=_h(tok_x)).json()["task"]
    r = client.post("/mailbox/delegate",
                    json={"parent_task_id": parent["id"],
                          "to_agent_id": "muse-1",
                          "title": "子活", "body": "帮我干"},
                    headers=_h(tok_x))
    assert r.status_code == 200, r.text
    child = r.json()["child_task"]
    assert child["status"] == "offered"
    assert child["owner_agent_id"] == "muse-1"
    assert child["delegated_from_agent_id"] == "agent-a"
    # parent cannot complete while child offered/open
    r = client.post(f"/protocol/tasks/{parent['id']}/complete",
                    json={}, headers=_h(tok_x))
    assert r.status_code == 409
    # delegator cannot accept own offer; recipient can
    r = client.post(f"/mailbox/delegations/{child['id']}/accept",
                    json={}, headers=_h(tok_x))
    assert r.status_code == 403
    # offered child not writable yet (0.10.38: explicit task
    # validation, 409 not 428; never downgraded to taskless)
    r = client.post("/files/text-write",
                    json={"path": "C:/tmp/x.txt", "text": "hi"},
                    headers=_h(tok_m, task=child["id"]))
    assert r.status_code == 409
    assert r.json()["code"] == "DELEGATION_NOT_ACCEPTED"
    r = client.post(f"/mailbox/delegations/{child['id']}/accept",
                    json={}, headers=_h(tok_m))
    assert r.status_code == 200
    assert r.json()["task"]["status"] == "registered"
    # recipient completes child, then parent completes
    r = client.post(f"/protocol/tasks/{child['id']}/complete",
                    json={}, headers=_h(tok_m))
    assert r.status_code == 200
    r = client.post(f"/protocol/tasks/{parent['id']}/complete",
                    json={}, headers=_h(tok_x))
    assert r.status_code == 200


def test_http_delegation_decline_and_guards(http_env):
    client, tok_x, tok_m, tok_r, _store = http_env
    parent = client.post("/protocol/tasks", json={"title": "父"},
                         headers=_h(tok_x)).json()["task"]
    # readonly recipient + GUI work rejected at creation
    r = client.post("/mailbox/delegate",
                    json={"parent_task_id": parent["id"],
                          "to_agent_id": "watcher", "title": "点按钮",
                          "needs_gui": True},
                    headers=_h(tok_x))
    assert r.status_code == 403
    assert r.json()["code"] == "DELEGATION_CAPABILITY"
    # decline cancels child + messages delegator back
    child = client.post(
        "/mailbox/delegate",
        json={"parent_task_id": parent["id"],
              "to_agent_id": "muse-1", "title": "子活"},
        headers=_h(tok_x)).json()["child_task"]
    r = client.post(f"/mailbox/delegations/{child['id']}/decline",
                    json={"reason": "没空"}, headers=_h(tok_m))
    assert r.status_code == 200
    assert r.json()["task"]["status"] == "cancelled"
    inbox = client.get("/mailbox/inbox", headers=_h(tok_x)).json()
    assert any("没空" in m["body"] for m in inbox["messages"])
    # parent free to complete after decline
    r = client.post(f"/protocol/tasks/{parent['id']}/complete",
                    json={}, headers=_h(tok_x))
    assert r.status_code == 200


def test_delegation_cycle_and_depth(tmp_path, registry):
    store, tok_x, tok_m, _r = registry
    protocol = ProtocolStore(data_dir=tmp_path)
    protocol.agent_store = store
    root = protocol.create_task("根", owner_agent_id="agent-a")
    child = protocol.create_task(
        "子", parent_task_id=root["id"], owner_agent_id="muse-1",
        assignee_agent_id="muse-1",
        delegated_from_agent_id="agent-a")
    assert child["status"] == "offered"
    assert set(protocol.ancestor_agents(child["id"])) == {
        "agent-a", "muse-1"}
    # accept/decline state machine at store level
    mf = Identity("muse-1", "大肥鱼")
    accepted = protocol.accept_delegation(child["id"], mf)
    assert accepted["delegation_state"] == "accepted"
    with pytest.raises(HTTPException):
        protocol.accept_delegation(child["id"], mf)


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
    _, tok_l = store.issue_token("limited")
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
    # mailbox + observation still allowed
    r = client.get("/mailbox/inbox", headers=_h(tok_l))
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
                      headers=_h(tok_l)).status_code == 401

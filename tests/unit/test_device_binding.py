"""Device binding: overlay source IP -> agent identity,
owner-panel approval only; the only authentication path.

Auth matrix covered: unknown device (register only, no access),
pending (still no access), bound (full identity-card rules),
bound + stray credential header, bound + wrong claimed id,
rejected (cooldown), unbound/revoked (access gone), public
source (never), capability denial + Operation recording for
device writes, panel approve/reject/unbind bridge, pending
spam caps.
"""
import pytest
from fastapi.testclient import TestClient

from fastmesh1211 import device as device_mod
from fastmesh1211.agents import AgentStore, agent_store, is_overlay_ip
from fastmesh1211.app import create_app
from fastmesh1211.desktop import PanelApi
from fastmesh1211.device import DevicePendingStore

DEV_IP = "100.99.0.7"      # Tailscale CGNAT range, not allowlisted
DEV2_IP = "100.99.0.8"
PUBLIC_IP = "203.0.113.9"


def dev_client(ip=DEV_IP):
    return TestClient(create_app(), client=(ip, 12345))


@pytest.fixture()
def bound_agent():
    """Agent in the global registry (service store), cleaned up."""
    agent_id = "devbind-test"
    if agent_store.get_agent(agent_id) is None:
        agent_store.create_agent(agent_id, "绑定测试", "operate")
    yield agent_id
    agent_store.unbind_device(DEV_IP)
    agent_store.unbind_device(DEV2_IP)
    agent_store.clear_device_rejection(DEV_IP)
    agent_store.clear_device_rejection(DEV2_IP)
    agent_store.delete_agent(agent_id)


def test_is_overlay_ip():
    assert is_overlay_ip("100.99.1.5")       # Tailscale v4
    assert is_overlay_ip("192.168.1.20")
    assert is_overlay_ip("10.0.0.5")
    assert is_overlay_ip("127.0.0.1")
    assert is_overlay_ip("fd7a:115c:a1e0::1")  # Tailscale v6
    assert not is_overlay_ip("203.0.113.9")
    assert not is_overlay_ip("8.8.8.8")
    assert not is_overlay_ip("testclient")
    assert not is_overlay_ip("")
    assert not is_overlay_ip(None)


def test_store_bind_authenticate_unbind(tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("muse-1", "大肥鱼", "readonly")
    assert store.authenticate_device(DEV_IP) is None
    store.bind_device(DEV_IP, "muse-1", "muse-1")
    ident = store.authenticate_device(DEV_IP)
    assert ident.agent_id == "muse-1"
    assert ident.auth_method == "device"
    assert ident.readonly and not ident.has("exec")
    assert ident.public()["auth_method"] == "device"
    # public source never authenticates, even if a row exists
    with pytest.raises(ValueError):
        store.bind_device(PUBLIC_IP, "muse-1")
    # expiry on the identity card applies to device auth too
    store.update_agent("muse-1", expires_at=1)
    assert store.authenticate_device(DEV_IP) is None
    store.update_agent("muse-1", expires_at=None)
    assert store.authenticate_device(DEV_IP) is not None
    # unbind revokes immediately
    assert store.unbind_device(DEV_IP)
    assert store.authenticate_device(DEV_IP) is None
    events = [a["event"] for a in store.audit()]
    assert "device_bound" in events and "device_unbound" in events


def test_revoke_and_delete_drop_bindings(tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("a-one", "甲", "operate")
    store.bind_device(DEV_IP, "a-one")
    store.revoke_agent("a-one")
    assert store.authenticate_device(DEV_IP) is None
    assert store.list_device_bindings() == []
    # nothing but a fresh panel approval revives the binding
    assert store.authenticate_device(DEV_IP) is None
    store.bind_device(DEV_IP, "a-one")
    store.delete_agent("a-one")
    assert store.list_device_bindings() == []


def test_pending_store_caps_and_prune(tmp_path, monkeypatch):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("muse-1", "大肥鱼", "operate")
    monkeypatch.setattr(device_mod, "agent_store", store)
    pending = DevicePendingStore(data_dir=tmp_path)
    row = pending.register(DEV_IP, "muse-1", "muse-1")
    assert row["count"] == 1
    row = pending.register(DEV_IP, "muse-1", "muse-1")
    assert row["count"] == 2
    assert len(pending.list_pending()) == 1
    # approval prunes the pending row from the panel view
    store.bind_device(DEV_IP, "muse-1", "muse-1")
    assert pending.list_pending() == []
    # row cap
    for i in range(device_mod.MAX_PENDING):
        pending.register(f"100.99.1.{i}", f"dev{i}")
    with pytest.raises(ValueError):
        pending.register("100.99.2.1", "one-too-many")


def test_unknown_device_register_only_no_access(bound_agent):
    client = dev_client()
    # not bound, not allowlisted: register/status only
    assert client.get("/snapshot").status_code == 403
    assert client.get("/agents/me").status_code == 403
    resp = client.post("/device/register",
                       json={"device_name": "muse-1",
                             "agent_id": bound_agent})
    assert resp.status_code == 200
    assert resp.json()["status"] == "pending"
    # pending still grants nothing
    assert client.get("/agents/me").status_code == 403
    status = client.get("/device/status").json()
    assert status["status"] == "pending"
    # panel sees the request
    panel = PanelApi.__new__(PanelApi)
    agents = panel.get_agents()
    assert any(d["ip"] == DEV_IP
               for d in agents["device_pending"])
    assert any(d["ip"] == DEV_IP
               for d in panel.get_overview()["device_pending"])


def test_bound_device_full_rules(bound_agent):
    panel = PanelApi.__new__(PanelApi)
    client = dev_client()
    client.post("/device/register",
                json={"device_name": "muse-1",
                      "agent_id": bound_agent})
    resp = panel.approve_device(DEV_IP, bound_agent, "muse-1")
    assert resp["ok"]
    assert not any(d["ip"] == DEV_IP
                   for d in resp["device_pending"])
    assert any(b["ip"] == DEV_IP and b["agent_id"] == bound_agent
               for b in resp["device_bindings"])
    # identity is the bound agent, no credential presented
    me = client.get("/agents/me")
    assert me.status_code == 200
    assert me.json()["agent"]["agent_id"] == bound_agent
    assert me.json()["agent"]["auth_method"] == "device"
    assert client.get("/snapshot").status_code == 200
    # register again reports bound
    again = client.post("/device/register", json={}).json()
    assert again["status"] == "bound" and again["active"]
    # owner renamed the device in Tailscale: bound re-register
    # refreshes the stored display name, binding unchanged
    renamed = client.post(
        "/device/register",
        json={"device_name": "muse-renamed"}).json()
    assert renamed["status"] == "bound"
    assert renamed["device_name"] == "muse-renamed"
    assert agent_store.device_binding(DEV_IP)["device_name"] \
        == "muse-renamed"
    assert client.get("/device/status").json()["device_name"] \
        == "muse-renamed"
    # a stray credential header is ignored (device trust);
    # wrong claimed id is refused loudly
    me2 = client.get("/agents/me",
                     headers={"X-FastMesh-Token": "fm_old_stale"})
    assert me2.status_code == 200
    bad = client.get("/agents/me",
                     headers={"X-FastMesh-Agent-Id": "someone-else"})
    assert bad.status_code == 403
    assert bad.json()["code"] == "AGENT_IDENTITY_MISMATCH"
    # write goes through Operation recording as this agent
    resp = client.post("/mailbox/messages",
                       json={"to_agent_id": "owner",
                             "body": "设备绑定测试"})
    assert resp.status_code == 200
    # unbind revokes immediately
    assert panel.unbind_device(DEV_IP)["ok"]
    assert client.get("/agents/me").status_code == 403


def test_bound_readonly_capability_denied(bound_agent):
    agent_store.update_agent(bound_agent, tier="readonly")
    try:
        agent_store.bind_device(DEV_IP, bound_agent, "muse-1")
        client = dev_client()
        resp = client.post("/exec", json={"command": "echo hi"})
        assert resp.status_code == 403
        assert resp.json()["code"] in ("READONLY_AGENT",
                                       "CAPABILITY_DENIED")
    finally:
        agent_store.update_agent(bound_agent, tier="operate")


def test_reject_cooldown_and_clear(bound_agent):
    panel = PanelApi.__new__(PanelApi)
    client = dev_client(DEV2_IP)
    client.post("/device/register",
                json={"device_name": "muse-1"})
    assert panel.reject_device(DEV2_IP, "muse-1")["ok"]
    resp = client.post("/device/register",
                       json={"device_name": "muse-1"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "DEVICE_REJECTED"
    assert client.get("/device/status").json()["status"] == \
        "rejected"
    assert panel.clear_device_rejection(DEV2_IP)["ok"]
    resp = client.post("/device/register",
                       json={"device_name": "muse-1"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "pending"


def test_public_source_cannot_register():
    client = dev_client(PUBLIC_IP)
    resp = client.post("/device/register",
                       json={"device_name": "evil"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "DEVICE_NOT_OVERLAY"
    assert client.get("/device/status").json()["status"] == \
        "not_overlay"


def test_approve_new_agent():
    panel = PanelApi.__new__(PanelApi)
    client = dev_client(DEV2_IP)
    client.post("/device/register",
                json={"device_name": "newdev",
                      "agent_id": "devbind-new"})
    try:
        resp = panel.approve_device_new(
            DEV2_IP, "devbind-new", "新设备", "readonly",
            {"file_read": True, "intent_l1": True}, "newdev")
        assert resp["ok"]
        me = client.get("/agents/me").json()
        assert me["agent"]["agent_id"] == "devbind-new"
        assert me["agent"]["tier"] == "readonly"
        assert me["agent"]["auth_method"] == "device"
    finally:
        agent_store.unbind_device(DEV2_IP)
        agent_store.delete_agent("devbind-new")


def test_only_device_binding_authenticates(monkeypatch):
    from fastmesh1211.core import settings
    # Bound loopback device (conftest seed): no header needed.
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    resp = client.get("/agents/me")
    assert resp.status_code == 200
    assert resp.json()["agent"]["agent_id"] == "unit-test"
    assert resp.json()["agent"]["auth_method"] == "device"
    # Allowlisted but unbound: 401 with binding guidance.
    monkeypatch.setattr(settings, "allowed_ips",
                        {"127.0.0.1", "100.99.9.9"})
    stranger = TestClient(create_app(),
                          client=("100.99.9.9", 50000))
    resp = stranger.get("/agents/me")
    assert resp.status_code == 401
    assert "/device/register" in resp.json()["instruction"]
    # Register/status are the only unknown-device routes.
    assert stranger.get("/device/status").status_code == 200
    assert stranger.get("/health").status_code == 403

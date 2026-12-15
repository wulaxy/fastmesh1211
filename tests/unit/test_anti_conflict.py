"""0.10.37 anti-conflict minimal set: GUI fencing, instance_id,
mailbox four-word convention (docs), requires_gui declaration."""
import pathlib

import pytest
from fastapi import HTTPException

from fastmesh1211 import agents as agents_mod
from fastmesh1211.agents import GuiLease, Identity
from fastmesh1211.client import FastMesh1211Client
from fastmesh1211.lifecycle import gui_busy_error, gui_serial
from fastmesh1211.protocol import ProtocolStore

ROOT = pathlib.Path(__file__).resolve().parents[2]
XQ = Identity("agent-a", "Muse")
MF = Identity("muse-1", "大肥鱼")


def test_fencing_epoch_changes_on_holder_change():
    now = [1000.0]
    lease = GuiLease(idle_seconds=300, clock=lambda: now[0])
    granted, holder = lease.acquire(XQ, "t1", "任务一")
    assert granted
    epoch1 = holder["lease_epoch"]
    assert lease.validate("agent-a", epoch1)
    # same holder refresh: epoch unchanged
    now[0] += 10
    granted, holder = lease.acquire(XQ, "t1", "任务一")
    assert granted and holder["lease_epoch"] == epoch1
    # idle expiry -> other agent takes over: old epoch fenced out
    now[0] += 301
    granted, holder = lease.acquire(MF, "t2", "任务二")
    assert granted and holder["lease_epoch"] > epoch1
    assert not lease.validate("agent-a", epoch1)
    assert lease.validate("muse-1", holder["lease_epoch"])
    # force release fences the current holder too
    epoch2 = holder["lease_epoch"]
    assert lease.release(reason="owner_force_release")
    assert not lease.validate("muse-1", epoch2)


def test_renewal_only_real_gui_activity():
    now = [1000.0]
    lease = GuiLease(idle_seconds=300, clock=lambda: now[0])
    _, holder = lease.acquire(XQ, "t1", "")
    epoch = holder["lease_epoch"]
    # reads / snapshots / validate never renew
    now[0] += 200
    assert lease.current() is not None
    assert lease.validate("agent-a", epoch)
    now[0] += 101  # 301s since last real GUI write
    assert lease.current() is None
    # touch with stale epoch does not renew a new holder
    _, holder = lease.acquire(MF, "t2", "")
    now[0] += 200
    lease.touch_activity("muse-1", epoch)  # old epoch: no-op
    now[0] += 101
    assert lease.current() is None
    # touch with current epoch (real GUI write) renews
    _, holder = lease.acquire(XQ, "t1", "")
    now[0] += 200
    lease.touch_activity("agent-a", holder["lease_epoch"])
    now[0] += 200
    assert lease.current() is not None


def test_queued_old_holder_write_rejected():
    """Granted, then lease lost while queued: gui_serial fencing
    re-check rejects with holder facts, body never runs."""
    lease = agents_mod.gui_lease
    lease.reset()
    granted, holder = lease.acquire(XQ, "t1", "任务一")
    assert granted
    # Simulate: request granted under epoch1, lease force-released
    # and taken by another agent before it executes.
    lease.release(reason="owner_force_release")
    granted, holder2 = lease.acquire(MF, "t2", "任务二")
    assert granted
    # Old holder's next GUI write: immediate 409 with holder info
    class Req:
        headers = {"x-fastmesh-task": "t1"}
        state = type("S", (), {"fastmesh_identity": XQ})()
    ran = []
    with pytest.raises(HTTPException) as exc:
        gen = gui_serial(Req())
        next(gen)
        ran.append(True)
    assert exc.value.status_code == 409
    detail = exc.value.detail
    assert detail["code"] == "GUI_BUSY"
    assert detail["holder_agent_id"] == "muse-1"
    assert detail["do_not_retry"] is True
    assert detail["lease_epoch"] == holder2["lease_epoch"]
    assert not ran
    lease.reset()


def test_gui_busy_error_carries_lease_epoch():
    err = gui_busy_error({"holder_agent_id": "muse-1",
                          "holder_display_name": "大肥鱼",
                          "lease_epoch": 7})
    assert err.detail["lease_epoch"] == 7
    assert err.detail["do_not_retry"] is True


def test_requires_gui_declaration_no_reservation(tmp_path):
    store = ProtocolStore(data_dir=tmp_path)
    task = store.create_task("要桌面", owner_agent_id="agent-a",
                             requires_gui=True)
    assert task["requires_gui"] is True
    # declaration reserves nothing: lease still free for anyone
    lease = GuiLease()
    granted, _ = lease.acquire(MF, "other", "")
    assert granted
    plain = store.create_task("不要桌面", owner_agent_id="agent-a")
    assert plain["requires_gui"] is False


def test_instance_id_recorded_timeline_and_stats(tmp_path):
    store = ProtocolStore(data_dir=tmp_path)
    task = store.create_task("实例", owner_agent_id="agent-a",
                             instance_id="inst-a")
    assert task["instance_id"] == "inst-a"
    store.record_execution(task["id"], kind="exec", summary="x",
                           agent_id="agent-a", instance_id="inst-a")
    store.record_execution(task["id"], kind="exec", summary="y",
                           agent_id="agent-a", instance_id="inst-b")
    rows = store.timeline()
    assert {r["instance_id"] for r in rows} == {"inst-a", "inst-b"}
    stats = store.stats()
    row = [a for a in stats["per_agent"]
           if a["agent_id"] == "agent-a"][0]
    assert set(row["instances"]) == {"inst-a", "inst-b"}


def test_client_auto_instance_id_header():
    c1 = FastMesh1211Client("http://127.0.0.1:8001", token="t",
                            agent_id="agent-a")
    c2 = FastMesh1211Client("http://127.0.0.1:8001", token="t",
                            agent_id="agent-a")
    assert c1.instance_id and c1.instance_id != c2.instance_id
    assert c1._auth_headers()["X-FastMesh-Instance-Id"] == \
        c1.instance_id
    c3 = FastMesh1211Client("http://127.0.0.1:8001", token="t",
                            instance_id="fixed-1")
    assert c3.instance_id == "fixed-1"


def test_mailbox_four_words_in_skills_and_docs():
    for rel in ["AGENTS.md", "SKILL.md",
                "skills/fastmesh-host-io/SKILL.md",
                "agentkit/START-HERE.md", "agentkit/CONNECT.md",
                "docs/API.md", "docs/AGENTS.md"]:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for word in ["收到", "接受", "完成", "卡住"]:
            assert word in text, f"{rel} missing {word}"

"""Module-trimmed MCP tools + act auto-delta + error next-step.

Owner-decided direction: server keeps the full capability set,
the model only sees what it lacks elsewhere (gui/shell/fs).
Act with a baseline returns the element delta, saving the
follow-up observe round trip.
"""
import pytest
from fastapi.testclient import TestClient

from fastmesh1211 import gui as gui_mod
from fastmesh1211 import state as state_mod
from fastmesh1211 import uia as uia_mod
from fastmesh1211.app import create_app
from fastmesh1211.client import FastMesh1211Client
from fastmesh1211.mcp_server import (
    CORE_TOOLS, MODULE_TOOLS, select_tools, tool_list_size)

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))
WIN = {"hwnd": 42, "pid": 7, "title": "app", "process": "a.exe"}


def _els(*names):
    return [{"name": n, "control_type": "Button",
             "automation_id": n.lower(), "depth": 1,
             "rect": {"x": 0, "y": 0, "width": 10, "height": 10},
             "enabled": True, "offscreen": False,
             "has_keyboard_focus": False} for n in names]


# ---------------------------------------------------------- modules
def test_module_groups():
    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    assert tuple(select_tools(c, "gui")) == MODULE_TOOLS["gui"]
    assert tuple(select_tools(c, "gui+shell")) == \
        MODULE_TOOLS["gui"] + ("exec",)
    assert tuple(select_tools(c, "gui+fs")) == \
        MODULE_TOOLS["gui"] + ("file",)
    assert tuple(select_tools(c, "gui+shell+fs")) == CORE_TOOLS
    assert tuple(select_tools(c, "core")) == CORE_TOOLS
    assert tuple(select_tools(c)) == CORE_TOOLS  # default compat
    # Order-insensitive spelling, stable output order.
    assert tuple(select_tools(c, "fs+gui")) == \
        MODULE_TOOLS["gui"] + ("file",)
    advanced = select_tools(c, "advanced")
    assert not set(advanced) & set(CORE_TOOLS)
    assert set(select_tools(c, "all")) == \
        set(advanced) | set(CORE_TOOLS)


def test_module_group_sizes_and_bad_group():
    assert tool_list_size("gui") < tool_list_size("core")
    assert tool_list_size("gui") < tool_list_size("gui+shell") \
        < tool_list_size("core")
    assert tool_list_size("gui+shell+fs") == \
        tool_list_size("core")
    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    for bad in ("bogus", "gui+bogus", "shell+shell", "gui+"):
        # "gui+" collapses to gui; the rest must raise.
        if bad == "gui+":
            assert tuple(select_tools(c, bad)) == \
                MODULE_TOOLS["gui"]
            continue
        with pytest.raises(ValueError, match="unknown MCP"):
            select_tools(c, bad)
        with pytest.raises(ValueError, match="unknown MCP"):
            tool_list_size(bad)


# --------------------------------------------------------- act delta
def _mock_walk(monkeypatch, elements, calls):
    def fake(**kw):
        calls.append(kw)
        return {"available": True, "window": WIN,
                "elements": elements, "count": len(elements),
                "truncated": False}
    monkeypatch.setattr(uia_mod, "foreground_elements", fake)


def _mock_click(monkeypatch):
    monkeypatch.setattr(gui_mod, "gui_click", lambda req: {
        "executed": True, "effect": "not_requested",
        "state_envelope": {"snapshot_id": "plain",
                           "elements": []},
        "state": {}})


def test_act_with_since_returns_delta_and_advances(monkeypatch):
    state_mod.remember_snapshot(
        "act-base", WIN, _els("OK", "Cancel"),
        agent_id="unit-test")
    calls = []
    _mock_walk(monkeypatch, _els("OK", "Save"), calls)
    _mock_click(monkeypatch)
    body = client.post("/act", headers=H, json={
        "action": "click", "x": 1, "y": 2,
        "since": "act-base"}).json()
    env = body["state_envelope"]
    assert env["diff_mode"] == "delta"
    assert [e["name"] for e in env["elements"]] == ["Save"]
    assert len(env["removed_keys"]) == 1
    assert env["elements_total"] == 2
    assert body["snapshot_id"] == env["snapshot_id"] != "act-base"
    # New baseline is remembered: next delta against it is empty.
    mode, upserts, removed = state_mod.diff_elements(
        env["snapshot_id"], WIN, _els("OK", "Save"),
        agent_id="unit-test")
    assert mode == "delta" and upserts == [] and removed == []


def test_act_without_since_does_not_walk(monkeypatch):
    calls = []
    _mock_walk(monkeypatch, _els("OK"), calls)
    _mock_click(monkeypatch)
    body = client.post("/act", headers=H, json={
        "action": "click", "x": 1, "y": 2}).json()
    assert calls == []  # no walk, no added latency
    assert body["state_envelope"]["elements"] == []
    assert "diff_mode" not in body["state_envelope"]


def test_act_delta_walk_failure_degrades(monkeypatch):
    monkeypatch.setattr(
        uia_mod, "foreground_elements",
        lambda **kw: {"available": False, "error": "no window",
                      "elements": [], "count": 0,
                      "truncated": False})
    _mock_click(monkeypatch)
    resp = client.post("/act", headers=H, json={
        "action": "click", "x": 1, "y": 2, "since": "act-base"})
    assert resp.status_code == 200  # action already executed
    env = resp.json()["state_envelope"]
    assert env["diff_mode"] == "unavailable"
    assert env["recovery"]


def test_act_sequence_one_delta_at_end(monkeypatch):
    state_mod.remember_snapshot(
        "seq-base", WIN, _els("OK"), agent_id="unit-test")
    calls = []
    _mock_walk(monkeypatch, _els("OK", "Done"), calls)
    _mock_click(monkeypatch)
    body = client.post("/act/sequence", headers=H, json={
        "steps": [{"action": "click", "x": 1, "y": 2},
                  {"action": "click", "x": 3, "y": 4,
                   "since": "ignored-per-step"}],
        "since": "seq-base"}).json()
    assert body["ok"] is True and body["completed"] == 2
    assert len(calls) == 1  # one walk, after the sequence
    env = body["state_envelope"]
    assert env["diff_mode"] == "delta"
    assert [e["name"] for e in env["elements"]] == ["Done"]


def test_sdk_act_auto_since_and_ctx_advance():
    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    c._observe_ctx = {"snapshot_id": "s1", "epoch": 3}
    seen = []

    def fake(method, path, body=None, **kw):
        seen.append((path, body))
        return {"executed": True,
                "state_envelope": {"snapshot_id": "s2",
                                   "diff_mode": "delta"}}

    c.request = fake
    c.act("click", x=1, y=2)
    assert seen[0][1]["since"] == "s1"
    assert seen[0][1]["expected_epoch"] == 3
    assert c._observe_ctx["snapshot_id"] == "s2"
    # Opt out with since="".
    c.act("click", x=1, y=2, since="")
    assert "since" not in seen[1][1]
    # Sequence: top-level since only.
    c.act_sequence([{"action": "click", "x": 1, "y": 2}])
    assert seen[2][0] == "/act/sequence"
    assert seen[2][1]["since"] == "s2"


# ------------------------------------------------------------ errors
def test_error_recovery_next_step():
    from fastmesh1211.errors import error_body
    for status, detail in [
            (409, {"code": "AMBIGUOUS_TARGET",
                   "candidates": []}),
            (404, "element not found"),
            (409, {"code": "GUI_BUSY"}),
            (423, {"code": "USER_TAKEOVER"}),
            (403, {"code": "CAPABILITY_DENIED"}),
            (409, {"code": "STALE_ELEMENT"}),
            (422, {"code": "NOT_INVOKABLE"})]:
        body = error_body(status, detail)
        assert body["recovery"], (status, detail)
        assert "retryable" in body

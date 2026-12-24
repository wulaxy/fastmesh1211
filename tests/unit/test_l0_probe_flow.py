"""0.11.30: L0 unchanged probe (snapshot/observe) + composite
sequence steps (wait/verify) server-side."""
import json

import pytest
from fastapi.testclient import TestClient

from fastmesh1211 import snapshot as snapshot_mod
from fastmesh1211 import state
from fastmesh1211.app import create_app
from fastmesh1211.client import FastMesh1211Client

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))

WIN = {"hwnd": 1, "title": "fg", "pid": 10, "process": "a.exe",
       "visible": True, "minimized": False, "foreground": True,
       "rect": {"x": 0, "y": 0, "width": 800, "height": 600}}


def _patch_desktop(monkeypatch, box):
    monkeypatch.setattr(snapshot_mod, "enum_windows",
                        lambda **kw: [dict(WIN)])
    monkeypatch.setattr(snapshot_mod, "_system_summary",
                        lambda detail=False: None)
    monkeypatch.setattr(snapshot_mod, "desktop_state",
                        lambda: {"state": "normal"})
    monkeypatch.setattr(snapshot_mod, "fresh_state",
                        lambda: json.loads(json.dumps(box["state"])))


def _patch_elements(monkeypatch, box):
    import fastmesh1211.uia as uia

    def fake_foreground(**kw):
        els = [dict(e) for e in box["elements"]]
        if kw.get("snapshot_id"):
            els = state.register_elements(
                kw["snapshot_id"], WIN, els, epoch=kw.get("epoch"),
                agent_id=kw.get("agent_id"))
        return {"available": True, "window": WIN, "elements": els,
                "count": len(els), "truncated": False}

    monkeypatch.setattr(uia, "foreground_elements", fake_foreground)


def _el(name):
    return {"name": name, "control_type": "Button",
            "automation_id": name.lower(),
            "rect": {"x": 0, "y": 0, "width": 10, "height": 10},
            "enabled": True, "offscreen": False,
            "has_keyboard_focus": False, "depth": 1}


def test_snapshot_probe_unchanged_returns_tiny_envelope(monkeypatch):
    box = {"state": {"foreground_window": {
        "hwnd": 1, "title": "fg", "process": "a.exe"},
        "cursor": {"x": 0, "y": 0}}}
    _patch_desktop(monkeypatch, box)
    full = client.get("/snapshot", headers=H).json()
    sid = full["snapshot_id"]
    assert "unchanged" not in full
    full_bytes = len(json.dumps(full).encode("utf-8"))

    r = client.get(f"/snapshot?probe=1&since={sid}", headers=H)
    body = r.json()
    assert body["unchanged"] is True
    assert body["version"]
    assert body["snapshot_id"] and body["snapshot_id"] != sid
    assert "windows" not in body and "system" not in body
    assert body["state_envelope"]["diff_mode"] == "unchanged"
    assert body["state_envelope"]["elements"] == []
    # ~250B vs full snapshot: big saving per no-op check.
    assert len(r.content) < 450
    assert len(r.content) < full_bytes * 0.4
    # the returned id is a fresh probe baseline
    again = client.get(
        f"/snapshot?probe=1&since={body['snapshot_id']}", headers=H).json()
    assert again["unchanged"] is True

    # Any decision-relevant change falls back to the full snapshot.
    box["state"]["cursor"] = {"x": 5, "y": 5}
    changed = client.get(
        f"/snapshot?probe=1&since={sid}", headers=H).json()
    assert "unchanged" not in changed
    assert changed["window_count"] == 1

    # Unknown / foreign baseline also falls back to full.
    assert "unchanged" not in client.get(
        "/snapshot?probe=1&since=nope", headers=H).json()


def test_observe_probe_unchanged_and_change(monkeypatch):
    box = {"state": {"foreground_window": dict(WIN),
                     "cursor": {"x": 0, "y": 0}},
           "elements": [_el("Save"), _el("Cancel")]}
    _patch_desktop(monkeypatch, box)
    _patch_elements(monkeypatch, box)
    base = client.get("/observe", headers=H).json()
    sid = base["snapshot_id"]
    assert base["state_envelope"]["diff_mode"] == "full"

    r = client.get(f"/observe?probe=1&since={sid}", headers=H)
    body = r.json()
    assert body["unchanged"] is True
    assert body["state_envelope"]["diff_mode"] == "unchanged"
    assert len(r.content) < 450
    sid2 = body["snapshot_id"]

    # Element change: delta upserts only, never unchanged.
    box["elements"] = [_el("Save"), _el("Cancel"), _el("Print")]
    changed = client.get(
        f"/observe?probe=1&since={sid2}", headers=H).json()
    assert "unchanged" not in changed
    env = changed["state_envelope"]
    assert env["diff_mode"] == "delta"
    assert [e["name"] for e in env["elements"]] == ["Print"]
    # A non-probe observe keeps the old full delta shape.
    plain = client.get(f"/observe?since={changed['snapshot_id']}",
                       headers=H).json()
    assert plain["state_envelope"]["diff_mode"] == "delta"
    assert plain["state_envelope"]["elements"] == []


def test_client_probe_tracks_own_baseline_without_breaking_observe():
    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        n = len(calls)
        return {"snapshot_id": f"s{n}", "state_envelope": {
            "snapshot_id": f"s{n}", "diff_mode":
                "unchanged" if n % 2 == 0 else "full",
            "elements": []}, "control": {"epoch": 1}}

    c.request = fake_request
    c.observe()                      # s1 -> observe ctx baseline
    c.snapshot(probe=True)           # uses ctx id s1, writes probe id s2
    c.snapshot(probe=True)           # uses probe id s2, not s1
    assert "probe=1" in calls[1] and "since=s1" in calls[1]
    assert "since=s2" in calls[2]
    assert c._observe_ctx["snapshot_id"] == "s1"


# ------------------------------------------- composite sequence steps
def _mock_click_and_find(monkeypatch, calls):
    from fastmesh1211 import gui as gui_mod
    from fastmesh1211 import uia as uia_mod

    def fake_click(req):
        calls.append(("click", req.x, req.y))
        return {"executed": True, "effect": "not_requested",
                "state_envelope": {"snapshot_id": "plain", "elements": []},
                "state": {}}

    def fake_elem_click(req):
        calls.append(("element_click", req.name or req.element_ref))
        return {"executed": True, "effect": "not_requested",
                "state_envelope": {"snapshot_id": "plain", "elements": []},
                "state": {}}

    monkeypatch.setattr(gui_mod, "gui_click", fake_click)
    monkeypatch.setattr(uia_mod, "gui_element_click", fake_elem_click)


def test_sequence_wait_verify_schema_validation():
    from fastapi import HTTPException

    from fastmesh1211.gui import ActRequest, ActSequenceRequest, _validate_act_sequence
    ok = ActSequenceRequest(steps=[
        ActRequest(action="element_click", name="Save"),
        ActRequest(action="wait",
                   condition={"kind": "element_exists", "name": "Saved"},
                   timeout=5),
        ActRequest(action="verify",
                   after={"kind": "visible", "name": "Saved"},
                   wait_ms=2000),
    ])
    _validate_act_sequence(ok)
    # wait without condition / bad kind / overlong timeout / no after on verify
    for bad in (
        ActRequest(action="wait"),
        ActRequest(action="wait", condition={"kind": "nope"}),
        ActRequest(action="wait",
                   condition={"kind": "window_exists", "process": "x"},
                   timeout=31),
        ActRequest(action="verify"),
        ActRequest(action="verify", after={"kind": "eval"}),
    ):
        with pytest.raises(HTTPException):
            _validate_act_sequence(ActSequenceRequest(steps=[bad]))
    # wait timeouts count toward the 30s budget
    with pytest.raises(HTTPException):
        _validate_act_sequence(ActSequenceRequest(steps=[
            ActRequest(action="wait",
                       condition={"kind": "window_exists",
                                  "process": "x"}, timeout=20),
            ActRequest(action="wait",
                       condition={"kind": "window_exists",
                                  "process": "y"}, timeout=20),
        ]))


def test_sequence_find_click_wait_verify_one_call(monkeypatch):
    from fastmesh1211 import state as state_mod
    from fastmesh1211 import waitcond
    calls = []
    _mock_click_and_find(monkeypatch, calls)

    def fake_wait(cond, timeout):
        calls.append(("wait", cond["name"], timeout))
        return {"met": True, "waited_ms": 12, "kind": "element_exists",
                "element": {"name": cond["name"]}}

    monkeypatch.setattr(waitcond, "wait_for", fake_wait)

    def fake_pred(after, wait_ms):
        calls.append(("verify", after["name"], wait_ms))
        return {"effect": "confirmed", "waited_ms": 3,
                "predicate": after, "observed": {}}

    monkeypatch.setattr(state_mod, "wait_predicate", fake_pred)
    body = client.post("/act/sequence", headers=H, json={
        "steps": [
            {"action": "element_click", "name": "Save"},
            {"action": "wait",
             "condition": {"kind": "element_exists", "name": "Saved"},
             "timeout": 5},
            {"action": "verify",
             "after": {"kind": "visible", "name": "Saved"},
             "wait_ms": 2000},
        ]}).json()
    assert body["ok"] is True, body
    assert body["completed"] == 3 and body["stopped_at"] is None
    assert [r["action"] for r in body["results"]] == [
        "element_click", "wait", "verify"]
    assert body["results"][1]["met"] is True
    assert body["results"][2]["effect"] == "confirmed"
    assert calls[0] == ("element_click", "Save")
    assert calls[1] == ("wait", "Saved", 5.0)
    assert calls[2] == ("verify", "Saved", 2000)


def test_sequence_wait_timeout_stops_before_verify(monkeypatch):
    from fastmesh1211 import state as state_mod
    from fastmesh1211 import waitcond
    calls = []
    _mock_click_and_find(monkeypatch, calls)
    monkeypatch.setattr(waitcond, "wait_for", lambda cond, timeout: {
        "met": False, "timed_out": True, "waited_ms": 50,
        "kind": "window_exists", "window": None})
    verify_called = []
    monkeypatch.setattr(state_mod, "wait_predicate",
                        lambda after, wait_ms: verify_called.append(1) or {})
    body = client.post("/act/sequence", headers=H, json={
        "steps": [
            {"action": "click", "x": 1, "y": 2},
            {"action": "wait",
             "condition": {"kind": "window_exists", "title_contains": "Done"},
             "timeout": 2},
            {"action": "verify",
             "after": {"kind": "visible", "name": "Done"}},
        ]}).json()
    assert body["ok"] is False
    assert body["code"] == "WAIT_TIMEOUT"
    assert body["completed"] == 1 and body["stopped_at"] == 1
    assert body["results"][-1]["met"] is False
    assert not verify_called  # remaining steps never executed
    assert len(calls) == 1  # only the click ran


def test_sequence_verify_failure_reports_and_stops(monkeypatch):
    from fastmesh1211 import state as state_mod
    calls = []
    _mock_click_and_find(monkeypatch, calls)
    monkeypatch.setattr(state_mod, "wait_predicate", lambda after, wait_ms: {
        "effect": "not_confirmed", "waited_ms": 20,
        "predicate": after, "observed": {"error": "uia unavailable"}})
    body = client.post("/act/sequence", headers=H, json={
        "steps": [
            {"action": "click", "x": 1, "y": 2},
            {"action": "verify",
             "after": {"kind": "visible", "name": "Done"},
             "wait_ms": 100},
            {"action": "click", "x": 9, "y": 9},
        ]}).json()
    assert body["ok"] is False
    assert body["code"] == "VERIFY_NOT_CONFIRMED"
    assert body["completed"] == 1 and body["stopped_at"] == 1
    assert body["observed"]["error"] == "uia unavailable"
    assert len(calls) == 1  # trailing click not executed


# ------------------------------------------- tool result lifecycle
def test_observe_brief_stores_result_and_fetches_by_id(monkeypatch):
    from fastmesh1211 import results as results_mod
    results_mod._reset_for_tests()
    box = {"state": {"foreground_window": dict(WIN),
                     "cursor": {"x": 0, "y": 0}},
           "elements": [_el("Save"), _el("Cancel"), _el("Print")]}
    _patch_desktop(monkeypatch, box)
    _patch_elements(monkeypatch, box)
    full = client.get("/observe", headers=H).json()
    brief_resp = client.get("/observe?brief=1", headers=H)
    brief = brief_resp.json()
    assert brief["brief"] is True and brief["result_id"].startswith("res_")
    assert brief["result_bytes"] > len(brief_resp.content) * 2
    assert len(brief_resp.content) < 900
    assert brief["state_envelope"]["elements_count"] == 3
    assert "elements" not in brief
    # full payload retrievable by id (same agent)
    r = client.get(f"/results/{brief['result_id']}", headers=H)
    assert r.status_code == 200
    got = r.json()
    env = got["state_envelope"]
    assert [e["name"] for e in env["elements"]] == [
        "Save", "Cancel", "Print"]
    assert set(got) >= set(full)
    # another agent cannot read it; unknown id is a structured 404
    other = client.get(f"/results/{brief['result_id']}",
                       headers={"X-FastMesh-Agent-Id": "someone-else"})
    assert other.status_code in (403, 404)
    missing = client.get("/results/res_nope", headers=H)
    assert missing.status_code == 404
    assert missing.json()["code"] == "RESULT_NOT_FOUND"


def test_result_store_binary_and_ttl():
    from fastmesh1211 import results as results_mod
    results_mod._reset_for_tests()
    stored = results_mod.put_result(
        "screenshot", b"\xff\xd8fakejpeg", content_type="image/jpeg",
        agent_id="unit-test")
    r = client.get(f"/results/{stored['result_id']}", headers=H)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/jpeg")
    assert r.content == b"\xff\xd8fakejpeg"
    # expire it manually -> 404
    results_mod._results[stored["result_id"]]["expires"] = 0
    gone = client.get(f"/results/{stored['result_id']}", headers=H)
    assert gone.status_code == 404


def test_client_brief_observe_does_not_advance_baseline():
    c = FastMesh1211Client("http://127.0.0.1:9", proxy="")
    c._observe_ctx = {"snapshot_id": "s1"}
    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        if "brief=1" in path:
            return {"brief": True, "result_id": "res_x", "snapshot_id": "s9"}
        return {"snapshot_id": "s2", "state_envelope": {
            "snapshot_id": "s2", "diff_mode": "full", "elements": []}}

    c.request = fake_request
    out = c.observe(brief=True)
    assert out["brief"] is True and c._observe_ctx["snapshot_id"] == "s1"
    calls.clear()
    c.observe(since="")  # full request still works after brief
    assert "brief" not in calls[0]

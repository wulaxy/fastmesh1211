"""0.10.44 efficiency batch: envelope/observe/act/refs/roi/errors."""
import pytest
from fastapi import HTTPException

from fastmesh1211 import state
from fastmesh1211.errors import error_body
from fastmesh1211.screenshot import resolve_screenshot_params


def test_envelope_and_refs():
    els = state.register_elements(
        "snap1", {"hwnd": 7, "pid": 9},
        [{"name": "OK", "automation_id": "ok",
          "control_type": "Button",
          "rect": {"x": 0, "y": 0, "width": 10, "height": 10}}],
        epoch=3, agent_id="agent-a")
    env = state.envelope(snapshot_id="snap1", window={"hwnd": 7},
                         elements=els)
    assert env["snapshot_id"] == "snap1"
    assert env["state_version"] >= 1
    assert els[0]["element_ref"] == "el_snap1_0"
    rec = state.lookup_ref("el_snap1_0")
    assert rec["name"] == "OK" and rec["epoch"] == 3
    assert state.lookup_ref("el_nope_0") is None


def test_stale_element_structured():
    exc = state.stale_element("el_x_0", "expired")
    body = error_body(exc.status_code, exc.detail)
    assert body["code"] == "STALE_ELEMENT"
    assert body["retryable"] is False
    assert body["reobserve_required"] is True
    assert "observe" in body["recovery"]


def test_structured_errors_all():
    for status, detail in [(403, "forbidden"), (404, "nope"),
                           (409, {"code": "GUI_BUSY",
                                  "message": "held"}),
                           (423, {"code": "USER_TAKEOVER",
                                  "message": "grabbed"}),
                           (500, "boom")]:
        body = error_body(status, detail)
        assert body["code"] and body["message"]
        assert isinstance(body["retryable"], bool)
        assert isinstance(body["reobserve_required"], bool)
        assert body["recovery"]
    # recovery never suggests bypassing authorization
    assert "bypass" in error_body(403, "forbidden")["recovery"]


def test_predicate_validation():
    assert state.validate_after({"kind": "visible", "name": "OK"})
    assert state.validate_after(
        {"kind": "text_contains", "text": "hi", "name": "Box"})
    with pytest.raises(HTTPException):
        state.validate_after({"kind": "eval", "expr": "1"})
    with pytest.raises(HTTPException):
        state.validate_after({"kind": "text_contains", "text": ""})
    assert state.wait_predicate(None)["effect"] == "not_requested"


def test_predicate_check_scoped(monkeypatch):
    from fastmesh1211 import uia
    tree = {"available": True, "window": {"title": "App"},
            "elements": [
                {"name": "Save", "automation_id": "", "value": "",
                 "control_type": "Button", "offscreen": False,
                 "has_keyboard_focus": True,
                 "rect": {"x": 0, "y": 0, "width": 5, "height": 5}},
                {"name": "Box", "automation_id": "b", "value": "hello",
                 "control_type": "Edit", "offscreen": False,
                 "has_keyboard_focus": False,
                 "rect": {"x": 0, "y": 0, "width": 5, "height": 5}}],
            "count": 2, "truncated": False}
    monkeypatch.setattr(uia, "foreground_elements",
                        lambda **kw: tree)
    assert state.check_predicate(
        {"kind": "visible", "name": "Save"})[0]
    assert state.check_predicate(
        {"kind": "focused", "name": "Save"})[0]
    assert not state.check_predicate(
        {"kind": "focused", "name": "Box"})[0]
    assert state.check_predicate(
        {"kind": "text_contains", "text": "hell",
         "automation_id": "b"})[0]
    ev = state.wait_predicate({"kind": "visible", "name": "Nope"},
                              wait_ms=0)
    assert ev["effect"] == "not_confirmed"


def test_screenshot_tiers():
    assert resolve_screenshot_params("low") == (50, 640)
    assert resolve_screenshot_params("standard") == (60, 960)
    assert resolve_screenshot_params("high") == (85, None)
    assert resolve_screenshot_params("low", quality=90,
                                     max_width=320) == (90, 320)
    with pytest.raises(HTTPException):
        resolve_screenshot_params("ultra")


def test_observe_act_routes_exist():
    from fastmesh1211.app import create_app
    paths = set(create_app().openapi()["paths"])
    assert "/observe" in paths and "/act" in paths
    assert "/snapshot" in paths  # compat


def test_act_bad_action_and_predicate():
    from fastmesh1211.gui import ActRequest, act
    with pytest.raises(HTTPException):
        act(ActRequest(action="explode"))
    with pytest.raises(HTTPException):
        act(ActRequest(action="click", x=1, y=2,
                       after={"kind": "eval"}))

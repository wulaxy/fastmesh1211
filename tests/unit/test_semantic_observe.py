"""P1: semantic observe filters + element payload slimming."""
import json

from fastapi.testclient import TestClient

from fastmesh1211 import snapshot as snapshot_mod
from fastmesh1211 import state
from fastmesh1211.app import create_app

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))

WIN = {"hwnd": 1, "title": "fg", "pid": 10, "process": "a.exe",
       "visible": True, "minimized": False, "foreground": True,
       "rect": {"x": 0, "y": 0, "width": 800, "height": 600}}


def _el(name, ctype="Button", aid="", x=10, y=10, w=20, h=20,
        enabled=True, offscreen=False, focus=False, depth=1):
    return {"name": name, "control_type": ctype,
            "automation_id": aid,
            "rect": {"x": x, "y": y, "width": w, "height": h},
            "enabled": enabled, "offscreen": offscreen,
            "has_keyboard_focus": focus, "depth": depth}


SAMPLES = [
    _el("Save", aid="save"),
    _el("Cancel", offscreen=True),
    _el("Save status", ctype="Text"),
    _el("Save", enabled=False),
    _el("Hidden", w=0),
]


def _patch(monkeypatch, elements):
    monkeypatch.setattr(snapshot_mod, "enum_windows", lambda **kw: [WIN])
    monkeypatch.setattr(snapshot_mod, "_system_summary",
                        lambda detail=False: None)
    monkeypatch.setattr(snapshot_mod, "desktop_state",
                        lambda: {"state": "normal"})
    monkeypatch.setattr(snapshot_mod, "fresh_state", lambda: {
        "foreground_window": WIN, "cursor": {"x": 0, "y": 0}})
    import fastmesh1211.uia as uia

    def fake_foreground(**kw):
        els = [dict(e) for e in elements]
        if kw.get("snapshot_id"):
            els = state.register_elements(
                kw["snapshot_id"], WIN, els, epoch=kw.get("epoch"),
                agent_id=kw.get("agent_id"))
        return {"available": True, "window": WIN, "elements": els,
                "count": len(els), "truncated": False}

    monkeypatch.setattr(uia, "foreground_elements", fake_foreground)


def _observe(query=""):
    r = client.get(f"/observe{query}", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def _names(body):
    return [e["name"] for e in body["state_envelope"]["elements"]]


def test_filters_single_and_combined(monkeypatch):
    _patch(monkeypatch, SAMPLES)
    # role tolerates lower case and a trailing "Control".
    for role in ("button", "Button", "ButtonControl"):
        body = _observe(f"?role={role}")
        assert sorted(_names(body)) == ["Cancel", "Hidden", "Save", "Save"]
        env = body["state_envelope"]
        assert env["matched"] == 4
        assert env["elements_total"] == 5
        assert all(e.get("element_ref") for e in env["elements"])

    assert sorted(_names(_observe("?name_contains=SAVE"))) == [
        "Save", "Save", "Save status"]
    assert _names(_observe("?visible=true")) == [
        "Save", "Save status", "Save"]
    assert _names(_observe("?visible=false")) == ["Cancel", "Hidden"]
    assert _names(_observe("?enabled=false")) == ["Save"]
    assert _names(_observe("?enabled=true")) == [
        "Save", "Cancel", "Save status", "Hidden"]

    only = _observe("?role=button&name_contains=save&visible=true"
                    "&enabled=true")
    assert _names(only) == ["Save"]
    env = only["state_envelope"]
    assert env["matched"] == 1 and env["elements_total"] == 5
    assert env["elements"][0]["element_ref"].startswith("el_")


def test_unfiltered_observe_unchanged_except_slim(monkeypatch):
    _patch(monkeypatch, SAMPLES)
    body = _observe()
    env = body["state_envelope"]
    assert _names(body) == [e["name"] for e in SAMPLES]
    assert env["diff_mode"] == "full"
    assert env["elements_total"] == 5
    assert "matched" not in env
    assert all(e.get("element_ref") for e in env["elements"])
    # Top-level metadata no longer repeats the window.
    assert "window" not in body["elements"]
    assert env["window"]["hwnd"] == WIN["hwnd"]


def test_slim_drops_empty_and_defaults_keeps_non_default():
    el = {"name": "x" * 100, "control_type": "Button",
          "automation_id": "", "rect": None, "enabled": True,
          "offscreen": False, "has_keyboard_focus": False,
          "depth": 0, "value": "v" * 90}
    slim = state.slim_element(el)
    for gone in ("automation_id", "rect", "enabled", "offscreen",
                 "has_keyboard_focus", "depth"):
        assert gone not in slim
    assert slim["name"] == "x" * 80 and slim["name_len"] == 100
    assert slim["value"] == "v" * 80 and slim["value_len"] == 90

    keep = state.slim_element({
        "name": "Off", "control_type": "Button", "automation_id": "a1",
        "enabled": False, "offscreen": True,
        "has_keyboard_focus": True, "depth": 3,
        "rect": {"x": 1, "y": 2, "width": 3, "height": 4}})
    assert keep["automation_id"] == "a1"
    assert keep["enabled"] is False and keep["offscreen"] is True
    assert keep["has_keyboard_focus"] is True and keep["depth"] == 3
    assert "name_len" not in keep


def test_long_name_truncated_but_ref_identity_is_full(monkeypatch):
    long_name = "A" * 120
    _patch(monkeypatch, [_el(long_name, aid="long")])
    body = _observe()
    got = body["state_envelope"]["elements"][0]
    assert got["name"] == long_name[:80]
    assert got["name_len"] == 120
    assert long_name not in json.dumps(got)
    rec = state.lookup_ref(got["element_ref"])
    assert rec is not None and rec["name"] == long_name
    # Delta keys stay stable between full server data and the slim
    # client view (same key from full name vs name+name_len).
    assert state.element_key({
        "name": long_name, "control_type": "Button",
        "automation_id": "long", "depth": 1}) \
        == state.element_key(got)


def test_filtered_observe_does_not_pollute_delta_baseline(monkeypatch):
    _patch(monkeypatch, SAMPLES)
    base = _observe()
    sid = base["snapshot_id"]
    assert base["state_envelope"]["diff_mode"] == "full"

    filtered = _observe(f"?role=button&since={sid}")
    env = filtered["state_envelope"]
    assert env["diff_mode"] == "filtered"
    assert env["reset"] is True
    assert env["base_snapshot_id"] is None
    assert len(env["elements"]) == 4

    # The baseline from the unfiltered observe is still intact.
    delta = _observe(f"?since={sid}")
    denv = delta["state_envelope"]
    assert denv["diff_mode"] == "delta"
    assert denv["base_snapshot_id"] == sid
    assert denv["elements"] == []


def _sample58():
    out = []
    for i in range(58):
        out.append(_el(f"Save changes to document item {i}",
                       ctype="Button" if i % 3 else "Text",
                       aid=f"item{i}", x=i, y=i,
                       depth=i % 4))
    return out


def test_size_58_elements_much_smaller():
    full = _sample58()
    slim = state.slim_elements(full)
    full_bytes = len(json.dumps(full, ensure_ascii=False,
                                separators=(",", ":")).encode("utf-8"))
    slim_bytes = len(json.dumps(slim, ensure_ascii=False,
                                separators=(",", ":")).encode("utf-8"))
    print(f"58-element sample: {full_bytes} -> {slim_bytes} bytes "
          f"({100 - round(slim_bytes * 100 / full_bytes)}% smaller)")
    assert slim_bytes < full_bytes * 0.8

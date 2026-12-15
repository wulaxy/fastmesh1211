"""Intent lanes: L1/L2/L3 risk classification, Operation
auto-record. 0.10.38: no lane needs a Task; L3 owner
confirmation bound to params remains."""
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fastmesh1211 import intent as intent_mod
from fastmesh1211.app import create_app
from fastmesh1211.core import settings
from fastmesh1211.intent import (
    CAPABILITIES,
    ConfirmationStore,
    _match_fields,
    _restore_clipboard,
    classify,
    high_risk_hits,
    params_hash,
    structured_diff,
)
from fastmesh1211.protocol import store as protocol_store

H = {"X-FastMesh-Agent-Id": "unit-test"}
client = TestClient(create_app(), client=("127.0.0.1", 50000))


@pytest.fixture
def strict():
    old = settings.admission_mode
    settings.admission_mode = "strict"
    yield
    settings.admission_mode = old


def _register(title="intent 测试"):
    r = client.post("/protocol/tasks", json={"title": title},
                    headers=H)
    assert r.status_code == 200
    return r.json()["task"]["id"]


# ------------------------------------------------------------ registry
def test_registry_contracts():
    for cap in CAPABILITIES.values():
        assert cap["lane"] in ("L1", "L2")
        assert cap["version"] >= 1
        assert cap["timeout_max"] >= cap["timeout_default"]
        assert cap["verify_contract"]
        assert isinstance(cap["side_effects"], list)
    l1 = {c for c, v in CAPABILITIES.items() if v["lane"] == "L1"}
    assert l1 == {"open_app_and_wait", "focus_window", "wait_for",
                  "observe_readonly"}
    r = client.get("/intent/capabilities", headers=H)
    assert r.status_code == 200
    assert r.json()["registry_version"]


def test_classify_escalation_and_no_downgrade():
    assert classify("open_app_and_wait", {"lane": "L3"})[0] == "L1"
    assert classify("fill_form", {"fields": [
        {"name": "备注", "value": "x"}]})[0] == "L2"
    lane, reasons = classify("fill_form", {"fields": [
        {"name": "支付金额", "value": "1"}]})
    assert lane == "L3" and reasons
    assert classify("activate_element",
                    {"element": {"name": "Send"}})[0] == "L3"
    assert classify("activate_element",
                    {"element": {"name": "Sender info"}})[0] == "L2"
    assert classify("activate_element",
                    {"element": {"name": "删除对话"}})[0] == "L3"
    # Resolved context escalates even when params looked clean.
    assert classify("activate_element",
                    {"element": {"automation_id": "btn1"}},
                    resolved_names=["确认付款"])[0] == "L3"
    assert high_risk_hits(["Submit order"]) == ["submit"]


def test_structured_diff():
    before = {"foreground": {"hwnd": 1, "title": "a"},
              "window_titles": ["a"], "window_count": 1}
    after = {"foreground": {"hwnd": 2, "title": "b"},
             "window_titles": ["a", "b"], "window_count": 2}
    d = structured_diff(before, after)
    assert d["foreground_changed"] is True
    assert d["windows_added"] == ["b"]
    assert d["windows_removed"] == []


# ------------------------------------------------------------ L1 lane
def test_l1_wait_no_task_strict_records_operation(strict):
    r = client.post("/intent", json={
        "intent": "wait_for",
        "params": {"condition": {"kind": "control_state",
                                 "state": "normal"},
                   "timeout": 1}}, headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lane"] == "L1"
    assert body["operation"]["implicit"] is True
    assert body["evidence"]["effect_status"] == "confirmed"
    rows = protocol_store.timeline(20)
    op_rows = [e for e in rows if e.get("operation")]
    assert op_rows and op_rows[0]["operation"]["lane"] == "L1"
    assert op_rows[0]["kind"] == "intent"


def test_l1_observe_no_task_strict(strict):
    r = client.post("/intent", json={
        "intent": "observe_readonly",
        "params": {"scope": "windows"}}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["lane"] == "L1"


def test_unknown_intent_denied(strict):
    r = client.post("/intent", json={"intent": "click_at",
                                     "params": {"x": 1, "y": 2}},
                    headers=H)
    assert r.status_code == 400
    assert r.json()["code"] == "UNKNOWN_INTENT"


def test_generic_click_taskless_strict(strict, monkeypatch):
    """0.10.38: generic click needs no task either; it records a
    taskless Operation with insufficient verification (input
    sent, no semantic postcondition) — not a fake confirmation."""
    from fastmesh1211 import gui
    monkeypatch.setattr(gui, "_screen_size", lambda: (1920, 1080))
    monkeypatch.setattr(gui.win_input, "click", lambda *a: None)
    monkeypatch.setattr(gui.win_input, "cursor_pos",
                        lambda: (10, 10))
    r = client.post("/gui/click", json={"x": 1, "y": 1}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["protocol_task_id"] is None
    assert r.json()["result"]["verification_category"] == \
        "success_insufficient_verification"


def test_l2_intent_taskless_strict(strict, monkeypatch):
    """0.10.38: L2 no longer requires registration."""
    monkeypatch.setattr(
        intent_mod, "_execute",
        lambda cap_id, p, cap, ctx: (
            {"submitted": False},
            {"effect_status": "confirmed"}))
    monkeypatch.setattr(intent_mod.activity, "is_locked",
                        lambda: False)
    r = client.post("/intent", json={
        "intent": "fill_form",
        "params": {"fields": [{"name": "备注", "value": "x"}]}},
        headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["lane"] == "L2"
    assert r.json()["protocol_task_id"] is None
    assert r.json()["operation_id"]


def test_open_app_args_upgrade(strict):
    r = client.post("/intent", json={
        "intent": "open_app_and_wait",
        "params": {"app": "notepad", "args": ["evil.txt"]}},
        headers=H)
    assert r.status_code == 409
    assert r.json()["code"] == "INTENT_UPGRADE_REQUIRED"


def test_open_app_path_upgrade(strict):
    r = client.post("/intent", json={
        "intent": "open_app_and_wait",
        "params": {"app": r"C:\Windows\System32\cmd.exe"}},
        headers=H)
    assert r.status_code == 409
    assert r.json()["code"] == "INTENT_UPGRADE_REQUIRED"


# ------------------------------------------------------------ fill_form
def _info(name, aid="", ctype="Edit", value=""):
    return {"name": name, "automation_id": aid,
            "control_type": ctype, "value": value, "depth": 1,
            "rect": {"x": 0, "y": 0, "width": 10, "height": 10},
            "enabled": True, "offscreen": False,
            "has_keyboard_focus": False, "class_name": ""}


def test_fill_match_ambiguity_stops():
    pairs = [(_info("备注"), object()), (_info("备注"), object())]
    with pytest.raises(HTTPException) as ei:
        _match_fields(pairs, [{"name": "备注", "value": "x"}])
    assert ei.value.status_code == 409
    assert ei.value.detail["code"] == "FIELD_AMBIGUOUS"
    with pytest.raises(HTTPException) as ei:
        _match_fields(pairs, [{"name": "不存在", "value": "x"}])
    assert ei.value.status_code == 404


# ------------------------------------------------------------ copy_reply
def test_clipboard_restore_guard():
    state = {"seq": 10, "text": "copied reply"}
    ok, _ = _restore_clipboard(
        "previous", "copied reply", 10,
        lambda: state["seq"], lambda: state["text"],
        lambda t: state.update(text=t, seq=11))
    assert ok and state["text"] == "previous"
    # Owner copied something else meanwhile: refuse overwrite.
    state = {"seq": 12, "text": "owner's new copy"}
    ok, note = _restore_clipboard(
        "previous", "copied reply", 10,
        lambda: state["seq"], lambda: state["text"],
        lambda t: state.update(text=t))
    assert not ok and "refusing" in note
    assert state["text"] == "owner's new copy"


# ------------------------------------------------------------ L3 confirm
def test_confirmation_store_lifecycle(tmp_path):
    store = ConfirmationStore(data_dir=tmp_path)
    params = {"fields": [{"name": "支付金额", "value": "secret"}]}
    item = store.create("fill_form", params, now=1000.0)
    assert item["status"] == "pending"
    assert "secret" not in item["summary"]
    assert item["params_hash"] == params_hash("fill_form", params)
    assert store.list_pending(now=1001.0)
    decided = store.decide(item["id"], True, now=1002.0)
    assert decided["status"] == "approved"
    store.consume(item["id"], now=1003.0)
    assert store.get(item["id"], now=1004.0)["status"] == "consumed"
    # Expiry.
    item2 = store.create("fill_form", params, ttl_seconds=10,
                         now=2000.0)
    assert store.get(item2["id"], now=3000.0)["status"] == "expired"
    with pytest.raises(HTTPException):
        store.decide(item2["id"], True, now=3000.0)
    # Deny.
    item3 = store.create("fill_form", params, now=4000.0)
    assert store.decide(item3["id"], False,
                        now=4001.0)["status"] == "denied"


def test_l3_flow_params_binding(strict, monkeypatch):
    tid = _register()
    headers = {**H, "X-FastMesh-Task": tid}
    params = {"window": {"title_contains": "x"},
              "fields": [{"name": "支付金额", "value": "9"}]}
    # No confirmation -> 409 required.
    r = client.post("/intent", json={"intent": "fill_form",
                                     "params": params},
                    headers=headers)
    assert r.status_code == 409
    assert r.json()["code"] == "CONFIRMATION_REQUIRED"
    # Create confirmation (agent side), still pending.
    r = client.post("/intent/confirmations",
                    json={"intent": "fill_form", "params": params},
                    headers=headers)
    assert r.status_code == 200, r.text
    cid = r.json()["confirmation"]["id"]
    assert r.json()["lane"] == "L3"
    r = client.post("/intent", json={
        "intent": "fill_form", "params": params,
        "confirmation_id": cid}, headers=headers)
    assert r.status_code == 409
    assert r.json()["code"] == "CONFIRMATION_PENDING"
    # Changed params -> bound-hash rejection.
    changed = {"window": {"title_contains": "x"},
               "fields": [{"name": "支付金额", "value": "999"}]}
    r = client.post("/intent", json={
        "intent": "fill_form", "params": changed,
        "confirmation_id": cid}, headers=headers)
    assert r.status_code == 409
    assert r.json()["code"] == "CONFIRMATION_PARAMS_CHANGED"
    # No HTTP approve route exists for the token holder.
    r = client.post(f"/intent/confirmations/{cid}/approve",
                    json={}, headers=headers)
    assert r.status_code in (404, 405)
    # Owner approves via panel store; execution then proceeds
    # (dispatch stubbed: no real desktop in unit tests).
    intent_mod.confirmations.decide(cid, True)
    monkeypatch.setattr(
        intent_mod, "_execute",
        lambda cap_id, p, cap, ctx: (
            {"submitted": False},
            {"effect_status": "confirmed"}))
    # Mutating lane checks takeover/serial; both pass headless.
    monkeypatch.setattr(intent_mod.activity, "is_locked",
                        lambda: False)
    r = client.post("/intent", json={
        "intent": "fill_form", "params": params,
        "confirmation_id": cid}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["lane"] == "L3"
    # Single-use: reuse rejected.
    r = client.post("/intent", json={
        "intent": "fill_form", "params": params,
        "confirmation_id": cid}, headers=headers)
    assert r.status_code == 409
    assert r.json()["code"] == "CONFIRMATION_CONSUMED"


def test_confirmation_create_taskless_and_wrong_task(strict):
    """0.10.38: L3 confirmation needs no Task (panel approval
    still required); explicit wrong task_id rejected 404."""
    r = client.post("/intent/confirmations", json={
        "intent": "fill_form",
        "params": {"fields": [{"name": "支付", "value": "1"}]}},
        headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["lane"] == "L3"
    r = client.post("/intent/confirmations", json={
        "intent": "fill_form",
        "params": {"fields": [{"name": "支付", "value": "1"}]}},
        headers={**H, "X-FastMesh-Task": "nope1234"})
    assert r.status_code == 404


def test_resolve_app_dedupes_same_stem(tmp_path, monkeypatch):
    desk = tmp_path / "Desktop"; desk.mkdir()
    menu = tmp_path / "Menu"; menu.mkdir()
    (desk / "Notepad++.lnk").write_bytes(b"x")
    (menu / "Notepad++.lnk").write_bytes(b"x")
    monkeypatch.setattr(intent_mod, "_shortcut_dirs",
                        lambda: [desk, menu])
    kind, target = intent_mod.resolve_app("notepad")
    assert kind == "shortcut" and target.endswith("Notepad++.lnk")
    (menu / "Notepad2.lnk").write_bytes(b"x")
    with pytest.raises(HTTPException) as ei:
        intent_mod.resolve_app("notepad")
    assert ei.value.detail["code"] == "APP_AMBIGUOUS"


def test_app_aliases():
    assert intent_mod._app_candidates("记事本")[0] == "notepad.exe"
    assert intent_mod._app_candidates("UU远程") == ["UU远程"]


def test_observe_elements_passes_explicit_filters(monkeypatch):
    import fastmesh1211.uia as uia_mod
    seen = {}
    def fake_gui_elements(**kwargs):
        seen.update(kwargs)
        return {"window": {}, "elements": [{"name": "x"}],
                "count": 1, "truncated": False}
    monkeypatch.setattr(uia_mod, "gui_elements", fake_gui_elements)
    result, evidence = intent_mod._do_observe(
        {"scope": "elements",
         "window": {"title_contains": "IntentTest032"}},
        CAPABILITIES["observe_readonly"])
    assert seen["name"] is None
    assert seen["automation_id"] is None
    assert result["data"]["count"] == 1
    assert evidence["effect_status"] == "confirmed"

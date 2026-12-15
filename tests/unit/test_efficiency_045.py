"""0.10.45 batch2: element diff, restricted sequence, verbs."""
import json
import random

import pytest
from fastapi import HTTPException

from fastmesh1211 import state
from fastmesh1211.agents import capability_for_route
from fastmesh1211.gui import (ActRequest, ActSequenceRequest,
                              _validate_act_sequence)
from fastmesh1211.mcp_server import CORE_SCHEMA_BUDGET, CORE_TOOLS, \
    tool_list_size
from fastmesh1211.protocol import _write_kind

WIN = {"hwnd": 11, "pid": 22}


def _el(name, aid="", ctype="Button", depth=1, x=0, **kw):
    return {"name": name, "automation_id": aid,
            "control_type": ctype, "depth": depth,
            "rect": {"x": x, "y": 0, "width": 10, "height": 10},
            "enabled": True, "offscreen": False,
            "has_keyboard_focus": False, **kw}


def test_diff_delta_and_apply_reproduces_full():
    rng = random.Random(45)
    for trial in range(30):
        base = [_el(f"E{i}", aid=f"a{i % 7}", x=i)
                for i in range(rng.randint(0, 40))]
        cur = [dict(e) for e in base]
        for _ in range(rng.randint(0, 8)):
            op = rng.choice(["add", "remove", "change", "rename"])
            if op == "add":
                cur.append(_el(f"N{trial}-{rng.randint(0,999)}",
                               x=rng.randint(0, 99)))
            elif op == "remove" and cur:
                cur.pop(rng.randrange(len(cur)))
            elif op == "change" and cur:
                i = rng.randrange(len(cur))
                cur[i] = {**cur[i], "rect": {"x": 999, "y": 0,
                                             "width": 10,
                                             "height": 10}}
            elif op == "rename" and cur:
                i = rng.randrange(len(cur))
                cur[i] = {**cur[i], "name": cur[i]["name"] + "!"}
        sid = f"diff{trial}"
        state.remember_snapshot(sid, WIN, base, agent_id="x")
        mode, up, rem = state.diff_elements(
            sid, WIN, cur, agent_id="x")
        assert mode == "delta"
        env = {"diff_mode": mode, "elements": up,
               "removed_keys": rem}
        merged = state.apply_delta(base, env)
        key = lambda e: (e["element_key"],  # noqa: E731
                         json.dumps(state._comparable(e),
                                    sort_keys=True))
        assert sorted(map(key, merged)) == sorted(
            map(key, state.keyed_elements(cur)))


def test_diff_reset_conditions():
    els = [_el("OK", aid="ok")]
    state.remember_snapshot("base1", WIN, els, agent_id="x")
    # unknown baseline
    assert state.diff_elements("nope", WIN, els,
                               agent_id="x")[0] == "full"
    # other agent
    assert state.diff_elements("base1", WIN, els,
                               agent_id="y")[0] == "full"
    # window changed / recycled pid
    assert state.diff_elements(
        "base1", {"hwnd": 12, "pid": 22}, els,
        agent_id="x")[0] == "full"
    assert state.diff_elements(
        "base1", {"hwnd": 11, "pid": 99}, els,
        agent_id="x")[0] == "full"
    # truncated either side
    assert state.diff_elements("base1", WIN, els, agent_id="x",
                               truncated=True)[0] == "full"
    state.remember_snapshot("base2", WIN, els, agent_id="x",
                            truncated=True)
    assert state.diff_elements("base2", WIN, els,
                               agent_id="x")[0] == "full"
    # walk params differ
    assert state.diff_elements("base1", WIN, els, agent_id="x",
                               depth=3)[0] == "full"
    # unchanged = empty delta
    mode, up, rem = state.diff_elements("base1", WIN, els,
                                        agent_id="x")
    assert (mode, up, rem) == ("delta", [], [])


def test_sequence_validation():
    ok = ActSequenceRequest(steps=[
        ActRequest(action="element_click", element_ref="el_a_0",
                   after={"kind": "visible", "name": "Done"}),
        ActRequest(action="type", text="hi")],
        depends_on_ui=[False, True])
    _validate_act_sequence(ok)
    # dependent step without guard
    with pytest.raises(HTTPException):
        _validate_act_sequence(ActSequenceRequest(
            steps=[ActRequest(action="click", x=1, y=1),
                   ActRequest(action="type", text="hi")],
            depends_on_ui=[False, True]))
    # non-act action / branch attempt
    with pytest.raises(HTTPException):
        _validate_act_sequence(ActSequenceRequest(
            steps=[ActRequest(action="exec")]))
    # limits
    with pytest.raises(HTTPException):
        _validate_act_sequence(ActSequenceRequest(
            steps=[ActRequest(action="key", key="a")] * 21))
    with pytest.raises(HTTPException):
        _validate_act_sequence(ActSequenceRequest(
            steps=[ActRequest(action="key", key="a",
                              wait_ms=20000)] * 2))
    with pytest.raises(HTTPException):
        _validate_act_sequence(ActSequenceRequest(steps=[]))
    # bad predicate still whitelist-only
    with pytest.raises(HTTPException):
        _validate_act_sequence(ActSequenceRequest(steps=[
            ActRequest(action="click", x=1, y=1,
                       after={"kind": "eval"})]))


def test_act_routes_recorded_and_gated():
    # /act previously bypassed Operation + capability admission
    assert _write_kind("POST", "/act") == "gui"
    assert _write_kind("POST", "/act/sequence") == "gui"
    assert capability_for_route("POST", "/act") == "desktop_gui"
    assert capability_for_route(
        "POST", "/act/sequence") == "desktop_gui"


def test_core_verbs_schema_slim():
    assert CORE_TOOLS == ("observe", "act", "act_sequence",
                          "intent", "wait_for", "exec", "file",
                          "mail")
    assert tool_list_size("core") <= CORE_SCHEMA_BUDGET
    assert tool_list_size("core") < 6114 // 2  # was 6114 bytes

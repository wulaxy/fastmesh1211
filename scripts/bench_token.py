#!/usr/bin/env python3
"""Fixed-scenario payload benchmark (deterministic, no real desktop).

Runs the same scripted observation sequence in-process against a
fake 58-element desktop and prints the response bytes the model
would have carried in context.  Run it on the current tree and on
an older commit/worktree to compare like for like:

    python scripts/bench_token.py
    git worktree add ../fm-baseline <old-commit>
    python ../fm-baseline/scripts/bench_token.py

Older code simply ignores the new query params (probe/brief) and
returns the full payload, which is exactly the before/after cost.
Payload bytes are a deterministic proxy for input tokens; the
final number is still host-reported model usage.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# Isolated config + a bound device for 127.0.0.1 before imports.
import os  # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="fastmesh-bench-"))
(_tmp / "data").mkdir(parents=True, exist_ok=True)
(_tmp / "data" / "agents.json").write_text(json.dumps({
    "agents": {"bench": {
        "agent_id": "bench", "display_name": "Bench",
        "tier": "operate", "color": "#2563eb", "enabled": True,
        "created_at": 0}},
    "audit": [],
    "device_bindings": {"127.0.0.1": {
        "agent_id": "bench", "device_name": "bench", "bound_at": 0}},
    "device_rejected": {},
}), encoding="utf-8")
os.environ["FASTMESH1211_CONFIG"] = str(_tmp / "config.json")
os.environ["FASTMESH1211_DATA_DIR"] = str(_tmp / "data")
os.environ["FASTMESH1211_ALLOWED_IPS"] = "127.0.0.1"
os.environ["FASTMESH1211_ADMISSION_MODE"] = "audit"

from fastapi.testclient import TestClient  # noqa: E402

from fastmesh1211 import snapshot as snapshot_mod  # noqa: E402
from fastmesh1211 import state  # noqa: E402
from fastmesh1211.app import create_app  # noqa: E402

H = {"X-FastMesh-Agent-Id": "bench"}
WIN = {"hwnd": 1, "title": "Bench", "pid": 10, "process": "bench.exe",
       "visible": True, "minimized": False, "foreground": True,
       "rect": {"x": 0, "y": 0, "width": 1280, "height": 800}}


def _el(i):
    return {"name": f"Action button number {i}", "control_type":
            "Button" if i % 3 else "Text", "automation_id": f"act{i}",
            "rect": {"x": i, "y": i, "width": 80, "height": 24},
            "enabled": True, "offscreen": False,
            "has_keyboard_focus": False, "depth": i % 4}


ELEMENTS = [_el(i) for i in range(58)]


def _install_fakes():
    snapshot_mod.enum_windows = lambda **kw: [dict(WIN)]
    snapshot_mod._system_summary = lambda detail=False: None
    snapshot_mod.desktop_state = lambda: {"state": "normal"}
    snapshot_mod.fresh_state = lambda: {
        "foreground_window": dict(WIN), "cursor": {"x": 0, "y": 0}}
    import fastmesh1211.uia as uia

    def fake_foreground(**kw):
        els = [dict(e) for e in ELEMENTS]
        if kw.get("snapshot_id"):
            els = state.register_elements(
                kw["snapshot_id"], WIN, els, epoch=kw.get("epoch"),
                agent_id=kw.get("agent_id"))
        return {"available": True, "window": WIN, "elements": els,
                "count": len(els), "truncated": False}

    uia.foreground_elements = fake_foreground


def run() -> dict:
    _install_fakes()
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    rows: list[tuple[str, int]] = []

    def call(name, method, url, **kw):
        r = client.request(method, url, headers=H, **kw)
        rows.append((name, len(r.content)))
        return r.json()

    snap = call("snapshot", "GET", "/snapshot")
    sid = snap["snapshot_id"]
    call("observe_full_58", "GET", "/observe")
    obs = client.get("/observe", headers=H).json()
    osid = obs["snapshot_id"]
    call("observe_delta_empty", "GET", f"/observe?since={osid}")
    # fixed "wait for background app" recheck loop: 5 no-op checks
    probe_sid = sid
    for i in range(5):
        body = client.get(
            f"/snapshot?probe=1&since={probe_sid}", headers=H)
        rows.append((f"recheck_{i + 1}", len(body.content)))
        probe_sid = body.json().get("snapshot_id", probe_sid)
    brief = client.get("/observe?brief=1", headers=H)
    rows.append(("observe_brief_full", len(brief.content)))
    stored = brief.json().get("result_id")
    fetch_row = None
    if stored and brief.json().get("brief"):
        full = client.get(f"/results/{stored}", headers=H)
        fetch_row = ("result_fetch_full", len(full.content))
        rows.append(fetch_row)

    from fastmesh1211 import mcp_server
    meta = {
        "version": getattr(__import__("fastmesh1211"), "__version__", "?"),
        "mcp_tool_count": len(mcp_server.TOOL_DESCRIPTIONS),
        "mcp_core_bytes": mcp_server.tool_list_size("core"),
        "mcp_all_bytes": mcp_server.tool_list_size("all"),
        "api_md_bytes": (ROOT / "docs/API.md").stat().st_size,
        "skill_top_bytes": (ROOT / "skills/SKILL.md").stat().st_size,
    }
    fixed_total = sum(size for name, size in rows
                      if name != "result_fetch_full")
    return {"rows": rows, "meta": meta, "total_bytes": fixed_total,
            "fetch_row": fetch_row}


def main() -> int:
    res = run()
    width = max(len(n) for n, _ in res["rows"]) + 2
    for name, size in res["rows"]:
        print(f"{name:<{width}} {size:>8} B")
    print("-" * (width + 12))
    print(f"{'total(excl fetch)':<{width}} {res['total_bytes']:>8} B")
    for k, v in res["meta"].items():
        print(f"{k}: {v}")
    print(json.dumps({"rows": res["rows"], "meta": res["meta"],
                      "total_bytes": res["total_bytes"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

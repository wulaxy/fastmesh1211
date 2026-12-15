"""0.8.1 optimisation-round tests: error shape, auth rate limit,
native key map, screenshot defaults, docs/OpenAPI/MCP consistency."""
import inspect
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from fastmesh1211 import security, win_input
from fastmesh1211.app import create_app
from fastmesh1211.mcp_server import TOOL_DESCRIPTIONS, tool_functions
from fastmesh1211.screenshot import screenshot

ROOT = Path(__file__).resolve().parents[2]
client = TestClient(create_app())
AUTH = {"X-FastMesh-Token": "unit-test-token"}


def test_error_shape_is_unified():
    resp = client.get("/gui/windows")
    assert resp.status_code == 401
    body = resp.json()
    # 0.10.46: structured 401 with device-binding guidance.
    assert body["code"] == "UNAUTHORIZED"
    assert body["message"] == "unauthorized"
    assert "/device/register" in body["instruction"]

    resp = client.get("/no-such-route", headers=AUTH)
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"

    resp = client.post("/gui/click", json={"x": "bad"}, headers=AUTH)
    assert resp.status_code == 422
    body = resp.json()
    assert body["code"] == "validation_error"
    assert body["errors"]


def test_auth_failure_rate_limit():
    security._clear_auth_failures("testclient")
    try:
        for _ in range(security.AUTH_FAIL_LIMIT):
            resp = client.get("/gui/windows",
                              headers={"X-FastMesh-Token": "wrong"})
            assert resp.status_code == 401
        resp = client.get("/gui/windows",
                          headers={"X-FastMesh-Token": "wrong"})
        assert resp.status_code == 429
        assert resp.json()["code"] == "rate_limited"
        # Even the right token is refused during the window.
        resp = client.get("/gui/windows", headers=AUTH)
        assert resp.status_code == 429
    finally:
        security._clear_auth_failures("testclient")
    # Cleared counter: normal service resumes.
    resp = client.post("/gui/click",
                       json={"x": 0, "y": 0, "button": "bad"},
                       headers=AUTH)
    assert resp.status_code == 400


def test_gzip_applied_to_large_json():
    resp = client.get("/files/list", params={"path": str(ROOT)},
                      headers={**AUTH, "Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    if len(resp.content) > 512:
        assert resp.headers.get("content-encoding") == "gzip"


def test_native_key_map():
    assert win_input.normalize_key("Return") == "enter"
    assert win_input.normalize_key("control") == "ctrl"
    assert win_input.key_vk("enter") == 0x0D
    assert win_input.key_vk("ctrl") == 0x11
    assert win_input.key_vk("f5") == 0x74
    assert win_input.key_vk("a") == ord("A")
    assert win_input.key_vk("7") == ord("7")
    assert win_input.key_vk("not-a-key") is None
    assert "space" in win_input.valid_keys()


def test_screenshot_defaults_are_jpeg():
    # 0.10.39 dual tier: quality/max_width default to None so
    # explicit params can win over the tier (standard 960/q60,
    # detail=high full-res q85; see test_efficiency_039).
    params = inspect.signature(screenshot).parameters
    assert params["format"].default.default == "jpeg"
    assert params["quality"].default.default is None
    assert params["max_width"].default.default is None
    assert params["detail"].default.default is None


def _api_doc_endpoints() -> set[tuple[str, str]]:
    text = (ROOT / "docs/API.md").read_text(encoding="utf-8")
    found = set()
    for method, path in re.findall(
            r"`(GET|POST|DELETE|PUT|PATCH) (/[^`?\s]*)", text):
        path = re.sub(r"\{[^}]+\}", "{}", path)
        found.add((method, path))
    # Combined line: POST /gui/element/click / POST /gui/element/focus
    for path in re.findall(r"/ (POST|GET) (/[^`\s]*)", text):
        found.add((path[0], re.sub(r"\{[^}]+\}", "{}", path[1])))
    return found


def _openapi_endpoints() -> set[tuple[str, str]]:
    doc = json.loads((ROOT / "docs/openapi.json").read_text("utf-8"))
    found = set()
    for path, ops in doc["paths"].items():
        for method in ops:
            found.add((method.upper(),
                       re.sub(r"\{[^}]+\}", "{}", path)))
    return found


def _live_endpoints() -> set[tuple[str, str]]:
    # app.openapi() forces FastAPI to materialise included routers.
    doc = create_app().openapi()
    return {(method.upper(), re.sub(r"\{[^}]+\}", "{}", path))
            for path, ops in doc["paths"].items() for method in ops}


def test_docs_openapi_and_live_routes_agree():
    live = _live_endpoints()
    assert _openapi_endpoints() == live
    assert _api_doc_endpoints() == live


def test_mcp_tools_cover_client_surface():
    class FakeClient:
        def __getattr__(self, name):
            return lambda *a, **k: {}

    tools = tool_functions(FakeClient())
    assert set(tools) == set(TOOL_DESCRIPTIONS)
    # Every MCP tool maps to a real client method of the same or a
    # documented name; no orphan tools.
    from fastmesh1211.client import FastMesh1211Client
    aliases = {"state": "state", "type_text": "type_text",
               "key": "key", "screenshot": "screenshot",
               "file_download": "file_download",
               "file_upload": "file_upload_raw",
               "exec_stream": "exec_stream"}
    for name in tools:
        method = aliases.get(name, name)
        assert hasattr(FastMesh1211Client, method), name

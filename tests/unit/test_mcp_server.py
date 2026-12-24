import base64
import json
from pathlib import Path

from fastmesh1211.mcp_server import TOOL_DESCRIPTIONS, tool_functions

ROOT = Path(__file__).resolve().parents[2]


class FakeClient:
    def __getattr__(self, name):
        return lambda *a, **kw: {}
    def health(self): return {"status": "ok"}
    def snapshot(self, events=5, screenshot=False, max_width=1280):
        return {"ok": True, "control": {"epoch": 0}}
    def sequence(self, ops, expected_epoch=None):
        return {"ok": True, "completed": len(ops)}
    def state(self): return {"state": "normal"}
    def system(self): return {}
    def windows(self): return {"windows": []}
    def screen(self): return {}
    def focus(self, **kwargs): return kwargs
    def click(self, x, y, button="left", clicks=1): return {"x": x, "y": y}
    def move(self, x, y): return {"x": x, "y": y}
    def scroll(self, x, y, amount, horizontal=False): return {"amount": amount}
    def drag(self, x1, y1, x2, y2, duration=0.5, button="left"): return {}
    def type_text(self, text): return {"text": text}
    def key(self, *keys): return {"keys": list(keys)}
    def clipboard_get(self): return {"text": ""}
    def clipboard_set(self, text): return {"length": len(text)}
    def launch(self, program, args=None, wait_title_contains=None, timeout=15):
        return {"program": program}
    def exec(self, program, args=None, cwd=None, timeout=300, detached=False,
             request_id=None, wait_seconds=0.0):
        return {"task_id": "t1"}
    def task(self, task_id, wait=0.0): return {"task_id": task_id}
    def task_events(self, task_id, after_seq=0, wait=0.0, limit=1000):
        return {"task_id": task_id, "events": []}
    def files_list(self, path): return {"path": path, "entries": []}
    def file_download(self, path, gzip=False): return b"hello"
    def file_upload_raw(self, path, data, gzip=False):
        return {"path": path, "size": len(data)}
    def screenshot(self, **params): return b"\xff\xd8fake-jpeg"
    def elements(self, **kwargs): return {"elements": []}
    def element_click(self, **kwargs): return {"method": "invoke"}
    def element_focus(self, **kwargs): return {"focused": True}
    def exec_stream(self, program, args=None, cwd=None, timeout=300,
                    heartbeat_seconds=5.0, request_id=None, after_seq=0):
        yield {"type": "start", "task_id": "t2"}
        yield {"type": "stdout", "line": "hi"}
        yield {"type": "exit", "task_id": "t2", "returncode": 0,
               "status": "done", "error": None}
    def file_stat(self, path, sha256=False): return {"path": path, "size": 5}
    def control_state(self): return {"state": "normal", "locked": False}
    def wait_resume(self, timeout=30): return {"resumed": True}
    def request_resume(self, reason=""): return {"status": "pending"}
    def events(self, **kwargs): return {"events": [], "latest_id": 0}
    def wait_event(self, **kwargs): return {"events": [], "timed_out": True}
    def adapters(self): return {"adapters": []}
    def wait_for(self, condition, timeout=30): return {"met": True}


def test_tool_mapping_covers_descriptions():
    tools = tool_functions(FakeClient())
    assert set(tools) == set(TOOL_DESCRIPTIONS)
    assert tools["health"]() == {"status": "ok"}
    assert tools["state"]()["state"] == "normal"
    assert tools["key"](["ctrl", "c"]) == {"keys": ["ctrl", "c"]}
    assert tools["element_click"](name="OK") == {"method": "invoke"}
    streamed = tools["exec_stream"]("prog")
    assert streamed["stdout"] == "hi" and streamed["returncode"] == 0


def test_screenshot_and_files_are_base64():
    tools = tool_functions(FakeClient())
    shot = tools["screenshot"]()
    assert base64.b64decode(shot["base64"]).startswith(b"\xff\xd8")
    down = tools["file_download"]("C:/tmp/a.txt")
    assert base64.b64decode(down["base64"]) == b"hello"
    up = tools["file_upload"]("C:/tmp/a.txt",
                               base64.b64encode(b"hello").decode())
    assert up["size"] == 5


def test_gui_core_includes_wait_event_and_screenshot():
    from fastmesh1211.mcp_server import (
        CORE_SCHEMA_BUDGET,
        CORE_TOOLS,
        MODULE_TOOLS,
        TOOL_DESCRIPTIONS,
        select_tools,
        tool_list_size,
    )
    for name in ("wait_event", "screenshot"):
        assert name in MODULE_TOOLS["gui"]
        assert name in CORE_TOOLS
        assert name in TOOL_DESCRIPTIONS
        assert name in select_tools(FakeClient(), "gui")
    assert tool_list_size("core") <= CORE_SCHEMA_BUDGET
    assert "GET /events/wait" in TOOL_DESCRIPTIONS["wait_event"]
    source = (ROOT / "agentkit/SOURCE.md").read_text(encoding="utf-8")
    assert "wait_event" in source and "GET /events/wait" in source
    assert "never poll `/events`" in source
    # 0.11.31: raw hand-built request mapping replaced by bundled CLI
    # full-path usage.
    assert "MCP→HTTP" not in source and "GET /observe" not in source
    assert 'cli.py" snapshot --json' in source
    assert "no PATH assumption" in source


def test_examples_are_valid():
    compile((ROOT / "examples/python_client.py").read_text(), "python_client.py", "exec")
    mcp = json.loads((ROOT / "examples/mcp.json").read_text())
    assert mcp["mcpServers"]["fastmesh1211"]["command"] == "fastmesh1211-mcp"
    env = (ROOT / "examples/.env.example").read_text()
    assert "FASTMESH1211_URL" in env and "FASTMESH1211_AGENT_ID" in env
    assert "FASTMESH1211_TOKEN" not in env

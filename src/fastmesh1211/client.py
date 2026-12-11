"""Small stdlib-only Python client for FastMesh1211."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


class FastMesh1211Error(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"FastMesh1211 request failed: HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class FastMesh1211Client:
    """Client for a FastMesh1211 service.

    Token resolution: explicit argument > FASTMESH1211_TOKEN >
    FASTMESH1211_TOKEN_FILE > ~/.config/fastmesh1211/token.txt.
    Legacy MUSE_AGENT_* variables and the pre-rename token path are
    honoured as fallbacks.
    A proxy can be supplied for tunnelled setups; by default the
    environment proxy is honoured by urllib.
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        proxy: str | None = None,
        timeout: float = 60,
    ):
        self.base_url = (base_url or (os.environ.get("FASTMESH1211_URL") or os.environ.get("MUSE_AGENT_URL")) or "http://127.0.0.1:8001").rstrip("/")
        if token is None:
            token = os.environ.get("FASTMESH1211_TOKEN") or os.environ.get("MUSE_AGENT_TOKEN")
        if not token:
            token_file = os.environ.get("FASTMESH1211_TOKEN_FILE") or os.environ.get("MUSE_AGENT_TOKEN_FILE")
            candidates = [Path(token_file)] if token_file else [
                Path.home() / ".config" / "fastmesh1211" / "token.txt",
                Path.home() / ".config" / "muse-agent" / "token.txt",
                Path.cwd() / "token.txt",
            ]
            for candidate in candidates:
                if candidate.is_file():
                    token = candidate.read_text(encoding="utf-8").strip()
                    break
        self.token = token or ""
        self.timeout = timeout
        if proxy:
            self._opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy})
            )
        elif proxy == "":
            self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        else:
            self._opener = urllib.request.build_opener()

    def request(self, method: str, path: str, body: Any = None, *, raw: bool = False, raw_body: bytes | None = None):
        headers = {"X-FastMesh-Token": self.token}
        data = None
        if raw_body is not None:
            data = raw_body
            headers["Content-Type"] = "application/octet-stream"
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as exc:
            raise FastMesh1211Error(exc.code, exc.read().decode("utf-8", "replace")) from exc
        if raw:
            return payload
        return json.loads(payload.decode("utf-8")) if payload else {}

    def health(self): return self.request("GET", "/health")
    def state(self): return self.request("GET", "/gui/state")
    def windows(self): return self.request("GET", "/gui/windows")
    def screen(self): return self.request("GET", "/gui/screen")
    def system(self): return self.request("GET", "/system")
    def focus(self, **kwargs): return self.request("POST", "/gui/focus", kwargs)
    def click(self, x: int, y: int, button: str = "left", clicks: int = 1):
        return self.request("POST", "/gui/click", {"x": x, "y": y, "button": button, "clicks": clicks})
    def move(self, x: int, y: int): return self.request("POST", "/gui/move", {"x": x, "y": y})
    def scroll(self, x: int, y: int, amount: int, horizontal: bool = False):
        return self.request("POST", "/gui/scroll", {"x": x, "y": y, "amount": amount, "horizontal": horizontal})
    def drag(self, x1: int, y1: int, x2: int, y2: int, duration: float = 0.5, button: str = "left"):
        return self.request("POST", "/gui/drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "duration": duration, "button": button})
    def type_text(self, text: str): return self.request("POST", "/gui/type", {"text": text})
    def key(self, *keys: str): return self.request("POST", "/gui/key", {"keys": list(keys)})
    def launch(self, program: str, args: list[str] | None = None, wait_title_contains: str | None = None, timeout: float = 15):
        return self.request("POST", "/gui/launch", {"program": program, "args": args or [], "wait_title_contains": wait_title_contains, "timeout": timeout})
    def clipboard_get(self): return self.request("GET", "/gui/clipboard")
    def clipboard_set(self, text: str): return self.request("POST", "/gui/clipboard", {"text": text})
    def exec(self, program: str, args: list[str] | None = None, cwd: str | None = None, timeout: int = 300, detached: bool = False):
        return self.request("POST", "/exec", {"program": program, "args": args or [], "cwd": cwd, "timeout": timeout, "detached": detached})
    def task(self, task_id: str): return self.request("GET", f"/tasks/{task_id}")
    def files_list(self, path: str):
        return self.request("GET", "/files/list?" + urllib.parse.urlencode({"path": path}))
    def file_download(self, path: str, gzip: bool = False) -> bytes:
        query = urllib.parse.urlencode({"path": path, "gzip": int(gzip)})
        return self.request("GET", f"/files/download?{query}", raw=True)
    def file_upload_raw(self, path: str, data: bytes, gzip: bool = False):
        query = urllib.parse.urlencode({"path": path, "gzip": int(gzip)})
        return self.request("POST", f"/files/upload-raw?{query}", raw_body=data)
    def screenshot(self, **params) -> bytes:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return self.request("POST", "/screenshot" + (f"?{query}" if query else ""), {}, raw=True)

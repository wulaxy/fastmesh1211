"""Small stdlib-only Python client for FastMesh1211."""
from __future__ import annotations

import hashlib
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

    def request(self, method: str, path: str, body: Any = None, *, raw: bool = False, raw_body: bytes | None = None, extra_headers: dict | None = None):
        headers = {"X-FastMesh-Token": self.token}
        if extra_headers:
            headers.update(extra_headers)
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

    # ---------------------------------------------------- UIA elements
    def elements(self, hwnd: int | None = None, title_contains: str | None = None,
                 process: str | None = None, max_depth: int = 6,
                 max_elements: int = 500, include_value: bool = False,
                 name: str | None = None, automation_id: str | None = None,
                 control_type: str | None = None):
        params = {k: v for k, v in {
            "hwnd": hwnd, "title_contains": title_contains,
            "process": process, "max_depth": max_depth,
            "max_elements": max_elements,
            "include_value": int(include_value), "name": name,
            "automation_id": automation_id, "control_type": control_type,
        }.items() if v is not None}
        return self.request("GET", "/gui/elements?" +
                            urllib.parse.urlencode(params))

    def element_click(self, **criteria):
        return self.request("POST", "/gui/element/click", criteria)

    def element_focus(self, **criteria):
        return self.request("POST", "/gui/element/focus", criteria)

    # ---------------------------------------------------- streaming exec
    def exec_stream(self, program: str, args: list[str] | None = None,
                    cwd: str | None = None, timeout: int = 300,
                    heartbeat_seconds: float = 5.0):
        """Yield NDJSON events (start/stdout/stderr/heartbeat/exit) live."""
        body = {"program": program, "args": args or [], "cwd": cwd,
                "timeout": timeout, "heartbeat_seconds": heartbeat_seconds}
        headers = {"X-FastMesh-Token": self.token,
                   "Content-Type": "application/json"}
        req = urllib.request.Request(
            self.base_url + "/exec/stream",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers, method="POST")
        try:
            resp = self._opener.open(req, timeout=max(self.timeout, timeout + 30))
        except urllib.error.HTTPError as exc:
            raise FastMesh1211Error(
                exc.code, exc.read().decode("utf-8", "replace")) from exc
        with resp:
            for raw_line in resp:
                raw_line = raw_line.strip()
                if raw_line:
                    yield json.loads(raw_line.decode("utf-8"))

    # ---------------------------------------------------- resumable files
    def file_stat(self, path: str, sha256: bool = False):
        query = urllib.parse.urlencode({"path": path, "sha256": int(sha256)})
        return self.request("GET", f"/files/stat?{query}")

    def upload_resumable(self, local_path: str, remote_path: str,
                         chunk_size: int = 256 * 1024, progress=None):
        """Chunked upload; re-running after an interruption skips chunks
        the server already has (session keyed by path+size+sha256)."""
        data_path = Path(local_path)
        size = data_path.stat().st_size
        digest = hashlib.sha256()
        with open(data_path, "rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(block)
        session = self.request("POST", "/files/upload-session/init", {
            "path": remote_path, "size": size,
            "sha256": digest.hexdigest(), "chunk_size": chunk_size})
        received = set(session["received_chunks"])
        chunk_size = session["chunk_size"]
        sent = 0
        with open(data_path, "rb") as fh:
            for index in range(session["total_chunks"]):
                chunk = fh.read(chunk_size)
                if index in received:
                    continue
                self.request(
                    "POST",
                    f"/files/upload-session/{session['session_id']}"
                    f"/chunks/{index}",
                    raw_body=chunk,
                    extra_headers={
                        "X-Chunk-Sha256": hashlib.sha256(chunk).hexdigest()})
                sent += len(chunk)
                if progress:
                    progress(index + 1, session["total_chunks"], sent)
        result = self.request(
            "POST",
            f"/files/upload-session/{session['session_id']}/complete", {})
        result["resumed_chunks"] = len(received)
        result["sent_bytes"] = sent
        return result

    def download_resumable(self, remote_path: str, local_path: str,
                           progress=None):
        """Range-based download; appends to an existing partial file."""
        stat = self.file_stat(remote_path)
        total = stat["size"]
        dest = Path(local_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        have = dest.stat().st_size if dest.is_file() else 0
        if have > total:
            have = 0
            dest.unlink()
        if have == total and total > 0:
            return {"path": str(dest), "size": total, "resumed_from": have}
        headers = {"X-FastMesh-Token": self.token}
        if have:
            headers["Range"] = f"bytes={have}-"
        query = urllib.parse.urlencode({"path": remote_path})
        req = urllib.request.Request(
            f"{self.base_url}/files/download?{query}",
            headers=headers, method="GET")
        try:
            resp = self._opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raise FastMesh1211Error(
                exc.code, exc.read().decode("utf-8", "replace")) from exc
        with resp:
            mode = "ab" if (have and resp.status == 206) else "wb"
            if mode == "wb":
                have = 0
            done = have
            with open(dest, mode) as out:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
        return {"path": str(dest), "size": dest.stat().st_size,
                "resumed_from": have}

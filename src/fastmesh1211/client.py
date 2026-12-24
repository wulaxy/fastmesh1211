"""Small stdlib-only Python client for FastMesh1211.

Transport notes (0.8.1 optimisation): one persistent HTTP connection
is reused across requests (keep-alive) instead of a fresh TCP +
proxy-CONNECT handshake per call, which matters over slow tunnels.
JSON responses are gzip-negotiated. Idempotent requests (GET/DELETE)
retry with backoff on connection errors and 502/503/504; POSTs are
never auto-retried because they may already have taken effect.
"""
from __future__ import annotations

import base64
import gzip as gzip_module
import hashlib
import http.client
import json
import os
import socket
import ssl
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

_IDEMPOTENT = {"GET", "HEAD", "DELETE", "OPTIONS"}


class _ConnectError(ConnectionError):
    """Connection could not be established; the request was never
    sent, so retrying is safe even for POST."""
_RETRY_STATUSES = {502, 503, 504}


class FastMesh1211Error(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(
            f"FastMesh1211 request failed: HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body
        # Parsed unified error fields when the server provides them.
        self.code = None
        self.message = None
        self.instruction = None
        self.wait_endpoint = None
        self.epoch = None
        self.recovery = None
        self.retryable = None
        self.reobserve_required = None
        self.task_id = None
        self.request_id = None
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict):
                detail = parsed.get("detail")
                nested = detail if isinstance(detail, dict) else {}
                self.code = parsed.get("code") or nested.get("code")
                self.message = parsed.get("message") or nested.get("message")
                # USER_TAKEOVER (423): what the Agent must do next.
                self.instruction = (parsed.get("instruction")
                                    or nested.get("instruction"))
                self.wait_endpoint = (parsed.get("wait_endpoint")
                                      or nested.get("wait_endpoint"))
                self.epoch = parsed.get("epoch", nested.get("epoch"))
                self.recovery = (parsed.get("recovery")
                                 or nested.get("recovery"))
                self.retryable = (parsed.get("retryable",
                                             nested.get("retryable")))
                self.reobserve_required = parsed.get(
                    "reobserve_required", nested.get("reobserve_required"))
                self.task_id = (parsed.get("task_id")
                                or nested.get("task_id"))
                self.request_id = (parsed.get("request_id")
                                   or nested.get("request_id"))
        except Exception:
            pass


def _env_proxy(base_url: str) -> str | None:
    host = urllib.parse.urlsplit(base_url).hostname or ""
    no_proxy = (os.environ.get("NO_PROXY") or os.environ.get("no_proxy")
                or "")
    for entry in no_proxy.split(","):
        entry = entry.strip().lower()
        if entry and (host == entry or host.endswith("." + entry)):
            return None
    scheme = urllib.parse.urlsplit(base_url).scheme
    for name in (f"{scheme}_proxy", f"{scheme.upper()}_PROXY",
                 "all_proxy", "ALL_PROXY"):
        if os.environ.get(name):
            return os.environ[name]
    return None


class _TaskScope:
    def __init__(self, client, task_id, restore_id):
        self.client = client
        self.task_id = task_id
        self.restore_id = restore_id

    def __enter__(self):
        self.client.protocol_task_id = self.task_id
        return self.task_id

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                # May 409 if child tasks are still open:
                # that propagates — honest, not swallowed.
                self.client.protocol_task("complete",
                                          task_id=self.task_id)
        finally:
            self.client.protocol_task_id = self.restore_id
        return False


class FastMesh1211Client:
    """Client for a FastMesh1211 service.

    Identity is the owner-bound overlay device: this machine's
    overlay source IP must be bound to your agent in the owner
    panel. First run on a new device: call register_device(),
    wait for panel approval, then use the client normally —
    there is no secret to configure. Configure
    FASTMESH1211_AGENT_ID (or agent_id=) so the server can
    reject a mismatched pairing instead of letting you act as
    another agent. A proxy (HTTP CONNECT) can be supplied for
    tunnelled setups; proxy="" disables proxying, proxy=None
    honours the environment. timeout is the default per-request
    ceiling; individual methods use shorter/longer tiers where
    appropriate.
    """

    def __init__(
        self,
        base_url: str | None = None,
        *,
        proxy: str | None = None,
        timeout: float = 60,
        retries: int = 2,
        agent_id: str | None = None,
        instance_id: str | None = None,
    ):
        self.base_url = (base_url
                         or os.environ.get("FASTMESH1211_URL")
                         or "http://127.0.0.1:8001").rstrip("/")
        self.agent_id = (agent_id
                         or os.environ.get("FASTMESH1211_AGENT_ID")
                         or "")
        # Instance id (0.10.37): auto-generated per client process,
        # log/timeline only — distinguishes instances of one agent,
        # never authorization. Override via env/arg for stable ids.
        self.instance_id = (instance_id
                            or os.environ.get(
                                "FASTMESH1211_INSTANCE_ID")
                            or uuid.uuid4().hex[:16])
        self.protocol_task_id: str | None = None
        # Optional intent statement for the bubble (0.10.38):
        # display only, absent = no penalty. set_intent() once
        # and writes carry it; per-call intent_text= overrides.
        self.intent_text: str = ""
        self.timeout = timeout
        self.retries = max(0, retries)
        self._proxy = _env_proxy(self.base_url) if proxy is None else proxy
        parts = urllib.parse.urlsplit(self.base_url)
        self._scheme = parts.scheme or "http"
        self._host = parts.hostname or "127.0.0.1"
        self._port = parts.port or (443 if self._scheme == "https" else 80)
        self._prefix = parts.path.rstrip("/")
        self._conn: http.client.HTTPConnection | None = None
        self._lock = threading.Lock()
        self.connections_opened = 0

    def _auth_headers(self) -> dict:
        # No credential header exists: the bound overlay source
        # IP is the identity. Agent id is a consistency check.
        headers = {}
        if getattr(self, "agent_id", ""):
            headers["X-FastMesh-Agent-Id"] = self.agent_id
        if getattr(self, "instance_id", ""):
            headers["X-FastMesh-Instance-Id"] = self.instance_id
        if getattr(self, "intent_text", ""):
            headers["X-FastMesh-Intent"] = urllib.parse.quote(
                self.intent_text)
        return headers

    def set_intent(self, text: str = "") -> None:
        """Optional one-line intent for the owner bubble. Purely
        a statement for display; never affects admission."""
        self.intent_text = (text or "")[:200]

    # ---------------------------------------------------------- transport
    def _open_connection(self, timeout: float) -> http.client.HTTPConnection:
        self.connections_opened += 1
        if self._proxy:
            proxy = urllib.parse.urlsplit(
                self._proxy if "://" in self._proxy
                else "http://" + self._proxy)
            sock = socket.create_connection(
                (proxy.hostname, proxy.port or 8080), timeout=timeout)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            target = f"{self._host}:{self._port}"
            lines = [f"CONNECT {target} HTTP/1.1",
                     f"Host: {target}",
                     "Proxy-Connection: Keep-Alive"]
            if proxy.username:
                creds = urllib.parse.unquote(proxy.username)
                if proxy.password:
                    creds += ":" + urllib.parse.unquote(proxy.password)
                lines.append("Proxy-Authorization: Basic " + base64.b64encode(
                    creds.encode()).decode())
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    sock.close()
                    raise ConnectionError("proxy closed during CONNECT")
                buf += chunk
            status = buf.split(b"\r\n", 1)[0].decode(errors="replace")
            if " 200" not in status:
                sock.close()
                raise ConnectionError(f"proxy CONNECT failed: {status}")
            if self._scheme == "https":
                sock = ssl.create_default_context().wrap_socket(
                    sock, server_hostname=self._host)
            conn = http.client.HTTPConnection(self._host, self._port,
                                              timeout=timeout)
            conn.sock = sock
            return conn
        if self._scheme == "https":
            return http.client.HTTPSConnection(self._host, self._port,
                                               timeout=timeout)
        return http.client.HTTPConnection(self._host, self._port,
                                          timeout=timeout)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False

    def _connection_alive(self) -> bool:
        sock = self._conn.sock if self._conn else None
        if sock is None:
            return False
        try:
            sock.setblocking(False)
            try:
                peeked = sock.recv(1, socket.MSG_PEEK)
            except (BlockingIOError, InterruptedError):
                return True  # open, nothing pending
            return bool(peeked)  # b"" means the peer closed
        except OSError:
            return False
        finally:
            try:
                sock.setblocking(True)
            except OSError:
                pass

    def _send_once(self, method: str, path: str, data: bytes | None,
                   headers: dict, timeout: float):
        """One request on the persistent connection.

        Returns (status, headers_dict, payload_bytes). Caller holds lock.
        """
        if self._conn is not None and not self._connection_alive():
            # Tunnel proxies silently drop idle keep-alive connections;
            # detect the corpse before sending so even POSTs recover.
            try:
                self._conn.close()
            finally:
                self._conn = None
        if self._conn is None:
            try:
                self._conn = self._open_connection(timeout)
            except Exception as exc:
                raise _ConnectError(str(exc)) from exc
        elif self._conn.sock is not None:
            self._conn.sock.settimeout(timeout)
        try:
            self._conn.request(method, self._prefix + path, body=data,
                               headers=headers)
            resp = self._conn.getresponse()
            payload = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            if resp.will_close:
                self._conn.close()
                self._conn = None
        except Exception:
            try:
                self._conn.close()
            finally:
                self._conn = None
            raise
        if resp_headers.get("content-encoding", "").lower() == "gzip":
            payload = gzip_module.decompress(payload)
        return resp.status, resp_headers, payload

    def request(self, method: str, path: str, body: Any = None, *,
                raw: bool = False, raw_body: bytes | None = None,
                extra_headers: dict | None = None,
                timeout: float | None = None,
                intent_text: str | None = None):
        headers = {**self._auth_headers(),
                   "Accept-Encoding": "gzip",
                   "Connection": "keep-alive"}
        if getattr(self, "protocol_task_id", None):
            headers["X-FastMesh-Task"] = self.protocol_task_id
        if intent_text:
            headers["X-FastMesh-Intent"] = urllib.parse.quote(
                intent_text[:200])
        if extra_headers:
            headers.update(extra_headers)
        data = None
        if raw_body is not None:
            data = raw_body
            headers["Content-Type"] = "application/octet-stream"
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        effective_timeout = self.timeout if timeout is None else timeout
        idempotent = method.upper() in _IDEMPOTENT
        attempts = 1 + max(self.retries, 0)
        last_exc: Exception | None = None
        for attempt in range(attempts):
            if attempt:
                time.sleep(min(0.5 * (2 ** (attempt - 1)), 4.0))
            try:
                with self._lock:
                    status, _resp_headers, payload = self._send_once(
                        method, path, data, headers, effective_timeout)
            except _ConnectError as exc:
                last_exc = exc
                continue  # never sent: safe to retry any method
            except (ConnectionError, http.client.HTTPException,
                    OSError) as exc:
                last_exc = exc
                if not idempotent:
                    break
                continue
            if (status in _RETRY_STATUSES and idempotent
                    and attempt < attempts - 1):
                continue
            if status >= 400:
                raise FastMesh1211Error(
                    status, payload.decode("utf-8", "replace"))
            if raw:
                return payload
            return json.loads(payload.decode("utf-8")) if payload else {}
        raise ConnectionError(
            f"FastMesh1211 {method} {path} failed after {attempts} "
            f"attempt(s): {last_exc}")

    def _open_stream(self, method: str, path: str, data: bytes | None,
                     headers: dict, timeout: float):
        """Dedicated (non-pooled) connection for streaming/large bodies.

        Returns (connection, response); caller closes the connection.
        """
        conn = self._open_connection(timeout)
        try:
            conn.request(method, self._prefix + path, body=data,
                         headers=headers)
            resp = conn.getresponse()
        except Exception:
            conn.close()
            raise
        if resp.status >= 400:
            payload = resp.read()
            conn.close()
            raise FastMesh1211Error(resp.status,
                                    payload.decode("utf-8", "replace"))
        return conn, resp

    def health(self):
        """Unauthenticated probe. A successful snapshot()
        implies health — do not chain health+snapshot."""
        return self.request("GET", "/health", timeout=min(self.timeout, 30))
    def state(self):
        """Desktop state from /snapshot (GET /gui/state was folded
        into snapshot.desktop_state in 0.10.28)."""
        snap = self.snapshot(events=0, include="monitors")
        out = dict(snap.get("desktop_state") or {})
        out["control"] = snap.get("control")
        out["monitors"] = snap.get("monitors")
        return out
    def _auto_since(self, since, filtered=False):
        """Delta by default: reuse the last observation baseline
        so repeat observes return only changed elements.
        Explicit ``since`` wins; ``since=""`` forces a full
        observation (baseline lost / context compacted);
        semantic-filtered observes never delta."""
        if since is not None:
            return since or None
        if filtered:
            return None
        ctx = getattr(self, "_observe_ctx", None) or {}
        return ctx.get("snapshot_id")

    def _remember_ctx(self, out, baseline_ok=True):
        env = out.get("state_envelope") or {}
        control = out.get("control") or env.get("control") or {}
        ctx = dict(getattr(self, "_observe_ctx", None) or {})
        if control.get("epoch") is not None:
            ctx["epoch"] = control["epoch"]
        # A filtered observation is not a server-side baseline;
        # keep the previous one so the next plain observe can
        # still delta against it.
        if baseline_ok and env.get("diff_mode") in (
                None, "full", "delta", "unchanged") \
                and env.get("snapshot_id"):
            ctx["snapshot_id"] = env["snapshot_id"]
        self._observe_ctx = ctx

    def windows(self): return self.request("GET", "/gui/windows", timeout=min(self.timeout, 30))
    def screen(self): return self.request("GET", "/gui/screen", timeout=min(self.timeout, 30))
    def system(self): return self.request("GET", "/system", timeout=min(self.timeout, 30))
    def snapshot(self, events: int = 0, screenshot: bool = False,
                 max_width: int | None = None,
                 quality: int | None = None,
                 detail: str | None = None,
                 include: str | list | None = None,
                 elements_depth: int = 6, elements_max: int = 300,
                since: str | None = None,
                probe: bool = False):
        """Lean snapshot in ONE request (implies health):
        foreground window + window_count/focus/control(epoch)/
        desktop_state/lease/activity/agent/version + compact
        system/capabilities. Heavy sections on
        demand: include="windows" (full list; or detail="1"),
        include="elements,screenshot" (standard screenshot tier
        960px q60; detail="high" or explicit max_width/quality
        upgrades), "system_detail" (disks/top_processes),
        "capabilities" (full flags), "monitors", "progress"
        (full progress; default piggyback is running-only, no
        tails/history). events=N adds recent events (default 0).
        With include="elements", repeat calls delta against the
        last baseline automatically; since="" forces full.
        probe=True (L0 check): reuses the last snapshot_id when
        since is omitted; if nothing decision-relevant changed the
        server answers {unchanged:true, version, snapshot_id,
        control} (~250B) instead of the full snapshot."""
        parts = {p.strip() for p in
                 (",".join(include) if isinstance(
                     include, (list, tuple)) else (include or "")
                  ).split(",") if p.strip()}
        if "elements" in parts:
            since = self._auto_since(since)
        elif probe and since is None:
            since = (getattr(self, "_probe_id", None)
                     or (getattr(self, "_observe_ctx", None) or {}).get(
                         "snapshot_id"))
        elif since == "":
            since = None
        params = {"events": events, "screenshot": int(screenshot),
                  "elements_depth": elements_depth,
                  "elements_max": elements_max}
        if probe:
            params["probe"] = 1
        for key, value in (("max_width", max_width),
                           ("quality", quality),
                           ("detail", detail), ("since", since)):
            if value is not None:
                params[key] = value
        if include:
            params["include"] = (",".join(include)
                                 if isinstance(include, (list, tuple))
                                 else include)
        query = urllib.parse.urlencode(params)
        out = self.request("GET", f"/snapshot?{query}",
                           timeout=min(self.timeout, 60))
        if "elements" in parts:
            self._remember_ctx(out, baseline_ok=True)
        elif probe and out.get("snapshot_id"):
            # Probe-only baseline: do not overwrite the element
            # baseline id (it has no stored element tree).
            self._probe_id = out["snapshot_id"]
        return out

    def observe(self, screenshot_tier: str = "none",
                detail: str | None = None,
                max_width: int | None = None,
                quality: int | None = None, events: int = 0,
                elements_depth: int = 6, elements_max: int = 300,
                since: str | None = None,
                include: str | list | None = None,
                role: str | None = None,
                name_contains: str | None = None,
                visible: bool | None = None,
                enabled: bool | None = None,
                probe: bool = False,
                brief: bool = False):
        """Unified one-call observe (0.10.44): state envelope +
        elements with element_refs; screenshot NOT default
        (screenshot_tier=low|standard|high on demand; legacy
        detail= also accepted). Semantic filters role/name_contains/
        visible/enabled return candidates only. Repeat observes
        delta against the last baseline automatically
        (diff_mode="delta": elements = changed only, plus
        removed_keys); since="" forces full when the baseline
        is no longer in context. probe=True (L0 check): when the
        desktop core digest and element delta are both unchanged,
        returns the ~250B {unchanged:true} response instead of the
        full envelope. brief=True stores the full payload on the
        server (10 min) and returns a summary + result_id (fetch
        later with result(result_id)); a brief result never
        advances the local element baseline. Remembers snapshot
        context transparently for act(); never auto-refreshes refs."""
        filtered = any(v is not None for v in
                       (role, name_contains, visible, enabled))
        since = self._auto_since(since, filtered=filtered)
        tier = detail or screenshot_tier
        params = {"screenshot_tier": tier,
                  "elements_depth": elements_depth,
                  "elements_max": elements_max}
        if probe:
            params["probe"] = 1
        if brief:
            params["brief"] = 1
        for k, v in (("max_width", max_width), ("quality", quality),
                     ("since", since), ("role", role),
                     ("name_contains", name_contains),
                     ("visible", visible), ("enabled", enabled)):
            if v is not None:
                params[k] = v
        if include:
            params["include"] = (",".join(include)
                                 if isinstance(include, (list, tuple))
                                 else include)
        out = self.request(
            "GET", "/observe?" + urllib.parse.urlencode(params),
            timeout=min(self.timeout, 60))
        if out.get("brief"):
            return out
        self._remember_ctx(out)
        if probe and out.get("snapshot_id"):
            self._probe_id = out["snapshot_id"]
        return out

    def act(self, action: str, after: dict | None = None,
            wait_ms: int = 0, **params):
        """Unified act: click|type|key|element_click|
        element_focus; returns executed/effect + envelope.
        Passes observed epoch and baseline transparently: with a
        prior observe, the envelope carries the post-act element
        delta (no follow-up observe round trip); since="" opts
        out. Stale refs fail explicitly (no auto-refresh)."""
        body = {"action": action, "after": after,
                "wait_ms": wait_ms, **params}
        ctx = getattr(self, "_observe_ctx", None) or {}
        if body.get("expected_epoch") is None \
                and ctx.get("epoch") is not None:
            body["expected_epoch"] = ctx["epoch"]
        if body.get("since") is None and ctx.get("snapshot_id"):
            body["since"] = ctx["snapshot_id"]
        elif body.get("since") == "":
            del body["since"]
        if not body.get("request_id"):
            # Every act write carries an idempotency key so a
            # retry after an unknown outcome can never execute twice.
            body["request_id"] = self._rid(None)
        out = self.request("POST", "/act", body,
                           timeout=max(self.timeout,
                                       wait_ms / 1000 + 30))
        if isinstance(out, dict) and (
                out.get("state_envelope") or {}
        ).get("diff_mode") in ("full", "delta"):
            self._remember_ctx(out)
        return out
    def act_sequence(self, steps: list, depends_on_ui=None,
                     request_id: str | None = None,
                     since: str | None = None):
        """Restricted sequence: homogeneous act steps, one round
        trip. depends_on_ui[i]=true requires step i-1 after guard.
        Fail stops; whole sequence never replayed (request_id).
        With a prior observe baseline, one delta envelope comes
        back after the sequence; since="" opts out."""
        body = {"steps": steps,
                "request_id": self._rid(request_id)}
        if depends_on_ui is not None:
            body["depends_on_ui"] = depends_on_ui
        since = self._auto_since(since)
        if since:
            body["since"] = since
        total_wait = sum(max(0, s.get("wait_ms") or 0)
                         for s in steps)
        out = self.request(
            "POST", "/act/sequence", body,
            timeout=max(self.timeout, total_wait / 1000 + 60))
        if isinstance(out, dict) and (
                out.get("state_envelope") or {}
        ).get("diff_mode") in ("full", "delta"):
            self._remember_ctx(out)
        return out

    # Model-side verbs (0.10.45): observe/act/exec/file.
    # exec and GUI stay separate (different risk/permission).
    def file(self, action: str, path: str, **kw):
        if action == "list":
            return self.files_list(path)
        if action == "read":
            return self.text_read(path)
        if action == "write":
            return self.text_write(path, kw.pop("text"),
                                   **kw)
        if action == "stat":
            return self.file_stat(path)
        if action == "download":
            return self.file_download(path)
        raise ValueError(f"unknown file action: {action}")

    def _rid(self, request_id):
        return request_id or uuid.uuid4().hex

    def sequence(self, ops: list, expected_epoch: int | None = None, request_id: str | None = None):
        """Ordered input ops in one request; see POST /gui/sequence.
        request_id makes retries safe (original outcome returned,
        ops never re-run; interrupted/unknown reported honestly)."""
        body = {"ops": ops}
        if expected_epoch is not None:
            body["expected_epoch"] = expected_epoch
        body["request_id"] = self._rid(request_id)
        return self.request("POST", "/gui/sequence", body,
                            timeout=max(self.timeout, 180))
    def focus(self, **kwargs): return self.request("POST", "/gui/focus", kwargs)
    def click(self, x: int, y: int, button: str = "left", clicks: int = 1, expected_epoch: int | None = None, verify: dict | None = None, verify_timeout: float = 5.0, request_id: str | None = None):
        return self.request("POST", "/gui/click", {"x": x, "y": y, "button": button, "clicks": clicks, "expected_epoch": expected_epoch, "verify": verify, "verify_timeout": verify_timeout, "request_id": self._rid(request_id)})
    def move(self, x: int, y: int, expected_epoch: int | None = None):
        return self.request("POST", "/gui/move", {"x": x, "y": y, "expected_epoch": expected_epoch})
    def scroll(self, x: int, y: int, amount: int, horizontal: bool = False, expected_epoch: int | None = None):
        return self.request("POST", "/gui/scroll", {"x": x, "y": y, "amount": amount, "horizontal": horizontal, "expected_epoch": expected_epoch})
    def drag(self, x1: int, y1: int, x2: int, y2: int, duration: float = 0.5, button: str = "left", expected_epoch: int | None = None):
        return self.request("POST", "/gui/drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "duration": duration, "button": button, "expected_epoch": expected_epoch})
    def type_text(self, text: str, expected_epoch: int | None = None, verify: dict | None = None, verify_timeout: float = 5.0, request_id: str | None = None):
        return self.request("POST", "/gui/type", {"text": text, "expected_epoch": expected_epoch, "verify": verify, "verify_timeout": verify_timeout, "request_id": self._rid(request_id)})
    def key(self, *keys: str, expected_epoch: int | None = None):
        return self.request("POST", "/gui/key", {"keys": list(keys), "expected_epoch": expected_epoch})
    def launch(self, program: str, args: list[str] | None = None, wait_title_contains: str | None = None, timeout: float = 15, request_id: str | None = None, expected_epoch: int | None = None, verify: dict | None = None, verify_timeout: float = 5.0):
        return self.request("POST", "/gui/launch", {"program": program, "args": args or [], "wait_title_contains": wait_title_contains, "timeout": timeout, "request_id": self._rid(request_id), "expected_epoch": expected_epoch, "verify": verify, "verify_timeout": verify_timeout}, timeout=max(self.timeout, timeout + 30))
    def wait_for(self, condition: dict, timeout: float = 30):
        """Long-poll a desktop condition (window/element/event/
        control_state) server-side; see POST /wait."""
        return self.request("POST", "/wait",
                            {"condition": condition, "timeout": timeout},
                            timeout=max(self.timeout, timeout + 30))
    def control_state(self): return self.request("GET", "/gui/control-state", timeout=min(self.timeout, 30))
    def request_resume(self, reason: str = ""):
        return self.request("POST", "/gui/request-resume",
                            {"reason": reason})
    def wait_resume(self, timeout: float = 30):
        # Long-poll: HTTP timeout must exceed the server-side wait.
        return self.request("GET", "/gui/wait-resume?" + urllib.parse.urlencode({"timeout": timeout}), timeout=max(self.timeout, timeout + 30))
    # ---------------------------------------------------- software events
    def events(self, since: int = 0, source: str | None = None,
               type: str | None = None, limit: int = 100):
        params = {k: v for k, v in {"since": since, "source": source,
                  "type": type, "limit": limit}.items() if v is not None}
        return self.request("GET", "/events?" +
                            urllib.parse.urlencode(params),
                            timeout=min(self.timeout, 30))

    def wait_event(self, since: int = 0, source: str | None = None,
                   type: str | None = None, timeout: float = 60):
        # Long-poll: HTTP timeout must exceed the server-side wait.
        params = {k: v for k, v in {"since": since, "source": source,
                  "type": type, "timeout": timeout}.items() if v is not None}
        return self.request("GET", "/events/wait?" +
                            urllib.parse.urlencode(params),
                            timeout=max(self.timeout, timeout + 30))

    def adapters(self):
        return self.request("GET", "/events/adapters",
                            timeout=min(self.timeout, 30))

    def set_adapter(self, adapter_id: str, enabled: bool):
        action = "enable" if enabled else "disable"
        return self.request(
            "POST", f"/events/adapters/{adapter_id}/{action}", {})

    def clipboard_get(self): return self.request("GET", "/gui/clipboard", timeout=min(self.timeout, 30))
    def clipboard_set(self, text: str, expected_epoch: int | None = None):
        return self.request("POST", "/gui/clipboard", {"text": text, "expected_epoch": expected_epoch})
    def virtual_clipboard_get(self):
        """Own per-agent virtual clipboard (never owner's)."""
        return self.request("GET", "/clipboard/virtual", timeout=min(self.timeout, 30))
    def virtual_clipboard_set(self, text: str):
        return self.request("POST", "/clipboard/virtual", {"text": text})
    def virtual_clipboard_clear(self):
        return self.request("DELETE", "/clipboard/virtual")
    def virtual_clipboard_paste(self, expected_epoch: int | None = None):
        """Paste own virtual text into focused window; owner
        system clipboard restored after the temporary swap."""
        return self.request("POST", "/clipboard/virtual/paste", {"expected_epoch": expected_epoch})
    def exec(self, program: str, args: list[str] | None = None, cwd: str | None = None, timeout: int = 300, detached: bool = False, request_id: str | None = None, wait_seconds: float = 0.0):
        """request_id: safe-retry idempotency key.  wait_seconds:
        wait inline for completion (one round trip for fast cmds).
        Inline stdout/stderr are head+tail ~2KB each with
        stdout_lines/stderr_lines totals; full text via
        stdout_file/stderr_file or task_output()."""
        return self.request("POST", "/exec", {"program": program, "args": args or [], "cwd": cwd, "timeout": timeout, "detached": detached, "request_id": self._rid(request_id), "wait_seconds": wait_seconds}, timeout=max(self.timeout, wait_seconds + 30))
    def task(self, task_id: str, wait: float = 0.0):
        return self.request("GET", f"/tasks/{task_id}?wait={wait}", timeout=max(min(self.timeout, 30), wait + 30))
    def task_output(self, task_id: str, stream: str = "stdout") -> str:
        """Full untruncated stdout/stderr (inline exec/task
        responses carry head+tail only)."""
        query = urllib.parse.urlencode({"stream": stream})
        data = self.request("GET", f"/tasks/{task_id}/output?{query}",
                            raw=True)
        return data.decode("utf-8", errors="replace") \
            if isinstance(data, (bytes, bytearray)) else str(data)
    def task_events(self, task_id: str, after_seq: int = 0, wait: float = 0.0, limit: int = 1000):
        query = urllib.parse.urlencode({"after_seq": after_seq, "wait": wait, "limit": limit})
        return self.request("GET", f"/tasks/{task_id}/events?{query}", timeout=max(min(self.timeout, 30), wait + 30))
    def files_list(self, path: str):
        return self.request("GET", "/files/list?" + urllib.parse.urlencode({"path": path}))
    def file_download(self, path: str, gzip: bool = False) -> bytes:
        query = urllib.parse.urlencode({"path": path, "gzip": int(gzip)})
        return self.request("GET", f"/files/download?{query}", raw=True)
    def file_upload_raw(self, path: str, data: bytes, gzip: bool = False):
        query = urllib.parse.urlencode({"path": path, "gzip": int(gzip)})
        return self.request("POST", f"/files/upload-raw?{query}", raw_body=data)
    def screenshot(self, brief: bool = False, **params):
        """Standard tier by default (960px, q60). Upgrade with
        detail="high" (full resolution q85) or explicit
        max_width=/quality= (explicit always wins). Crop
        (x/y/width/height) is unchanged: no default resize.
        brief=True returns a summary dict with result_id (image
        stored server-side; fetch via result(result_id))."""
        if brief:
            params["brief"] = 1
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        path = "/screenshot" + (f"?{query}" if query else "")
        if brief:
            return self.request("POST", path, {}, timeout=max(self.timeout, 120))
        return self.request("POST", path, {}, raw=True, timeout=max(self.timeout, 120))

    def result(self, result_id: str) -> bytes:
        """Fetch a stored observe JSON or screenshot bytes by id
        (results expire after 10 minutes; own agent only)."""
        return self.request(
            "GET", f"/results/{urllib.parse.quote(str(result_id))}",
            raw=True, timeout=min(self.timeout, 60))

    # ---------------------------------------------------- UIA elements
    def elements(self, hwnd: int | None = None, title_contains: str | None = None,
                 process: str | None = None, max_depth: int = 6,
                 max_elements: int = 300, include_value: bool = False,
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
                    heartbeat_seconds: float = 5.0,
                    request_id: str | None = None, after_seq: int = 0):
        """Yield NDJSON events (start/stdout/stderr/heartbeat/exit) live.
        With request_id, disconnect does not kill the command;
        reconnect with the same request_id+payload and
        after_seq=<last seq> to resume without gaps/duplicates."""
        body = {"program": program, "args": args or [], "cwd": cwd,
                "timeout": timeout, "heartbeat_seconds": heartbeat_seconds,
                "request_id": self._rid(request_id),
                "after_seq": after_seq}
        headers = {**self._auth_headers(),
                   "Content-Type": "application/json"}
        if self.protocol_task_id:
            headers["X-FastMesh-Task"] = self.protocol_task_id
        if getattr(self, "intent_text", ""):
            headers["X-FastMesh-Intent"] = urllib.parse.quote(
                self.intent_text)
        conn, resp = self._open_stream(
            "POST", "/exec/stream",
            json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers, timeout=max(self.timeout, timeout + 30))
        try:
            for raw_line in resp:
                raw_line = raw_line.strip()
                if raw_line:
                    yield json.loads(raw_line.decode("utf-8"))
        finally:
            conn.close()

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
        headers = self._auth_headers()
        if have:
            headers["Range"] = f"bytes={have}-"
        query = urllib.parse.urlencode({"path": remote_path})
        conn, resp = self._open_stream(
            "GET", f"/files/download?{query}", None, headers,
            timeout=max(self.timeout, 300))
        try:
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
        finally:
            conn.close()
        return {"path": str(dest), "size": dest.stat().st_size,
                "resumed_from": have}


    # ------------------------------------------ operation protocol
    def protocol_task(self, action: str, title: str | None = None,
                      task_id: str | None = None,
                      status: str | None = None,
                      parent_task_id: str | None = None,
                      claimed_actor_id: str = "",
                      note: str = "",
                      requires_gui: bool = False):
        """OPTIONAL explicit Task (subtask / long goal /
        owner-visible progress / explicit completion only).
        Ordinary writes need NO task — the server auto-records an
        Operation before execution. start remembers the id so
        later writes carry it automatically. parent_task_id makes
        a subtask; claimed_actor_id is self-report only."""
        if action == "start":
            out = self.request("POST", "/protocol/tasks",
                               {"title": title or "未命名任务",
                                "parent_task_id": parent_task_id,
                                "claimed_actor_id": claimed_actor_id,
                                "note": note,
                                "requires_gui": requires_gui})
            self.protocol_task_id = out["task"]["id"]
            return out
        tid = task_id or self.protocol_task_id
        if action == "list":
            return self.request("GET", "/protocol/tasks")
        if action == "get":
            return self.request("GET", f"/protocol/tasks/{tid}")
        if action in ("complete", "cancel"):
            out = self.request(
                "POST", f"/protocol/tasks/{tid}/{action}", {})
            if tid == self.protocol_task_id:
                self.protocol_task_id = None
            return out
        if action == "update":
            # status/title only; activity is derived from
            # operations, never self-reported (0.10.39).
            return self.request(
                "POST", f"/protocol/tasks/{tid}/update",
                {"status": status, "title": title})
        raise ValueError(f"unknown protocol task action: {action}")

    def timeline(self, limit: int = 20, detail: bool = False):
        """Slim summary rows by default; detail=True full
        payload with evidence. One row's full evidence:
        operation(id)."""
        return self.request(
            "GET", f"/timeline?limit={limit}"
                   f"&detail={int(detail)}")

    def text_read(self, path: str, max_bytes: int = 1048576):
        query = urllib.parse.urlencode(
            {"path": path, "max_bytes": max_bytes})
        return self.request("GET", f"/files/text-read?{query}")

    def text_write(self, path: str, text: str,
                   expected_hash: str | None = None,
                   request_id: str | None = None):
        return self.request("POST", "/files/text-write",
                            {"path": path, "text": text,
                             "expected_hash": expected_hash,
                             "request_id": self._rid(request_id)})

    def operations(self, limit: int = 100, **filters):
        query = urllib.parse.urlencode(
            {"limit": limit,
             **{k: v for k, v in filters.items() if v}})
        return self.request("GET", f"/protocol/operations?{query}")

    def operation(self, operation_id: str):
        return self.request(
            "GET", f"/protocol/operations/{operation_id}")

    def derived_activity(self):
        """Provable activity derived from operations (no
        self-reported thinking state)."""
        return self.request("GET", "/protocol/activity")

    def sessions(self, limit: int = 50, detail: bool = False):
        """Auto-grouped sessions, display only — not Tasks.
        Summary rows (no operation_ids) unless detail=True."""
        return self.request(
            "GET", f"/protocol/sessions?limit={limit}"
                   f"&detail={int(detail)}")

    def stats(self, detail: bool = False):
        """Trusted server-derived counts; no self-reported
        metrics. Slim totals+per-agent unless detail=True."""
        return self.request(
            "GET", f"/protocol/stats?detail={int(detail)}")

    def register_device(self, device_name: str = ""):
        """Ask the owner to bind this overlay device.
        No access until the owner approves in the panel; after
        approval this client works as your agent. Returns
        status pending/bound; raises on rejection/cooldown."""
        return self.request(
            "POST", "/device/register",
            {"device_name": device_name or self.agent_id,
             "agent_id": self.agent_id})

    def device_status(self):
        """Own-device binding state: bound/pending/rejected/
        unknown (no auth needed, reveals only this device)."""
        return self.request("GET", "/device/status")

    def agent_me(self):
        """Who I am (server-derived identity from the device
        binding; auth_method is always "device")."""
        return self.request("GET", "/agents/me")

    def agents(self):
        """Registry + presence facts (last request/current task/
        GUI lease holder). No fake online state."""
        return self.request("GET", "/agents")

    def gui_lease(self):
        return self.request("GET", "/gui/lease")

    def release_gui_lease(self):
        """Release MY GUI lease (409 GUI_BUSY for others until
        release or 5 min idle)."""
        return self.request("POST", "/gui/lease/release", {})

    def task_tree(self, limit: int = 100):
        return self.request("GET", f"/protocol/tree?limit={limit}")

    def subtask(self, title: str, claimed_actor_id: str = "",
                note: str = "",
                requires_gui: bool = False):
        """Register a child of the current task and switch to it.
        Returns a context manager: clean exit completes the child
        and restores the parent; exception/crash does NOT fake
        completion (task stays open -> stale server-side,
        never auto-completed). Parent completion is blocked while
        the child is open."""
        parent = self.protocol_task_id
        out = self.protocol_task(
            "start", title=title, parent_task_id=parent,
            claimed_actor_id=claimed_actor_id,
            note=note,
            requires_gui=requires_gui)
        return _TaskScope(self, out["task"]["id"], parent)

    def task_scope(self, title: str, claimed_actor_id: str = "",
                   parent_task_id: str | None = None,
                   note: str = "",
                   requires_gui: bool = False):
        """OPTIONAL explicit-Task context (subtask/long/
        owner-visible): with client.task_scope("..."): writes.
        Clean exit completes; exception leaves it open honestly
        (never auto-complete on crash). Plain writes without a
        scope are the normal path since 0.10.38."""
        out = self.protocol_task(
            "start", title=title, parent_task_id=parent_task_id,
            claimed_actor_id=claimed_actor_id,
            note=note,
            requires_gui=requires_gui)
        return _TaskScope(self, out["task"]["id"],
                          parent_task_id)

    # ------------------------------------------ intent lanes
    def capabilities(self):
        """Intent capability registry — on demand only, NOT
        part of the default flow: snapshot's compact
        capabilities already list the lanes/capabilities."""
        return self.request("GET", "/intent/capabilities")

    def intent(self, capability: str, params: dict | None = None,
               confirmation_id: str | None = None,
               request_id: str | None = None,
               intent_text: str = ""):
        """Run a semantic intent. No lane needs a Task (0.10.38);
        the server auto-creates the Operation before execution.
        L3 needs an owner-approved confirmation_id bound to the
        exact params. Optional intent_text shows on the bubble.
        Generic click/type are never L1."""
        body = {"intent": capability, "params": params or {},
                "intent_text": intent_text or self.intent_text}
        if confirmation_id:
            body["confirmation_id"] = confirmation_id
        if request_id:
            body["request_id"] = request_id
        return self.request("POST", "/intent", body,
                            timeout=max(self.timeout, 180))

    def open_app_and_wait(self, app: str, timeout: float = 15,
                          wait_title_contains: str | None = None):
        return self.intent("open_app_and_wait", {
            "app": app, "timeout": timeout,
            "wait_title_contains": wait_title_contains})

    def focus_window_intent(self, **criteria):
        return self.intent("focus_window", criteria)

    def observe_readonly(self, scope: str = "snapshot", **params):
        return self.intent("observe_readonly",
                           {"scope": scope, **params})

    def fill_form(self, fields: list, window: dict | None = None,
                  confirmation_id: str | None = None):
        """Fill named fields, verify values, never submit.
        High-risk field semantics escalate to L3 confirmation."""
        return self.intent("fill_form",
                           {"fields": fields, "window": window or {}},
                           confirmation_id=confirmation_id)

    def copy_reply(self, window: dict | None = None,
                   button: dict | None = None, restore: bool = True,
                   scroll_to_bottom: bool = False):
        """Click the reply copy button, return full text; previous
        clipboard restored only if unchanged since the copy."""
        return self.intent("copy_reply", {
            "window": window or {}, "button": button or {},
            "restore": restore,
            "scroll_to_bottom": scroll_to_bottom})

    def activate_element(self, element: dict,
                         window: dict | None = None,
                         confirmation_id: str | None = None,
                         verify: dict | None = None):
        return self.intent("activate_element", {
            "element": element, "window": window or {},
            "verify": verify}, confirmation_id=confirmation_id)

    def create_confirmation(self, capability: str, params: dict,
                            ttl_seconds: float = 180):
        """Request owner confirmation for an L3 intent. Approval
        happens only in the owner's panel; poll
        confirmation_status, then intent(..., confirmation_id)
        with the EXACT same params."""
        return self.request("POST", "/intent/confirmations", {
            "intent": capability, "params": params,
            "ttl_seconds": ttl_seconds})

    def confirmation_status(self, confirmation_id: str):
        return self.request(
            "GET", f"/intent/confirmations/{confirmation_id}")

    def window_action(self, hwnd: int, action: str, **kwargs):
        return self.request("POST", "/gui/window-action",
                            {"hwnd": hwnd, "action": action, **kwargs})

    def window_close(self, hwnd: int, **kwargs):
        return self.request("POST", "/gui/window-close",
                            {"hwnd": hwnd, "action": "close", **kwargs})

    def processes(self, limit: int = 100, name_contains: str = ""):
        query = urllib.parse.urlencode(
            {"limit": limit, "name_contains": name_contains})
        return self.request("GET", f"/system/processes?{query}")

    def process_kill(self, pid: int, create_time: float):
        return self.request("POST", "/system/process-kill",
                            {"pid": pid, "create_time": create_time})

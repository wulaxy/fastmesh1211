"""Software event bus: the PC -> Agent direction.

Local software (via hook adapters, see adapters.py) reports events
such as "agent task finished" or "waiting for confirmation". Events
are kept in a ring buffer, appended to ``events.jsonl`` in the data
directory, and exposed to the Agent through query + long-poll
endpoints so it can wait for completion instead of polling
screenshots.

Ingest is local-only: hook scripts run on this same machine, so
the route only accepts loopback / bind-address sources (plus
rate limiting) and is exempt from the IP allowlist. Reporting
an event grants no ability to operate the machine; every other
route requires an owner-bound device.

Delivery fallback: if a hook cannot reach the HTTP ingest endpoint
(for example it runs inside the host app's sandbox), it appends one
JSON line to ``events-inbox.jsonl`` in the data directory and the
bus drains that file on the next query/wait.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
import uuid
from collections import deque
from pathlib import Path

# No FastAPI import at module level: the desktop panel imports this
# module (read_recent) in the GUI process, and dragging the whole
# FastAPI stack in made the first click on the 监听 page stall for
# ~0.4s.  The router is built by make_router() in the service only.
from .core import atomic_tmp, file_stamp, logger, settings

MAX_EVENTS = 1000
MAX_PAYLOAD_BYTES = 256 * 1024
MAX_JSONL_BYTES = 8 * 1024 * 1024
INGEST_RATE_LIMIT = 240          # accepted+rejected per IP per minute
INGEST_RATE_WINDOW = 60.0
DEDUPE_WINDOW = 20.0             # seconds (10-30s idempotency window)
DEDUPE_MAX_KEYS = 1000
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


def events_path(data_dir: Path | None = None) -> Path:
    return (data_dir or settings.data_dir) / "events.jsonl"


def inbox_path(data_dir: Path | None = None) -> Path:
    """Legacy single inbox file (still drained for older hooks)."""
    return (data_dir or settings.data_dir) / "events-inbox.jsonl"


def inbox_dir(data_dir: Path | None = None) -> Path:
    return (data_dir or settings.data_dir) / "events-inbox"


def inbox_drop_path(data_dir: Path | None = None) -> Path:
    """Per-process, per-write unique inbox file: no cross-process
    rename race with the legacy shared file."""
    return inbox_dir(data_dir) / (
        f"{os.getpid()}-{uuid.uuid4().hex[:12]}.jsonl")



class EventBus:
    """Thread-safe ring buffer + JSONL persistence + inbox drain."""

    def __init__(self, data_dir: Path | None = None,
                 max_events: int = MAX_EVENTS):
        self.data_dir = Path(data_dir) if data_dir else settings.data_dir
        self._events: deque[dict] = deque(maxlen=max_events)
        self._lock = threading.Lock()
        # Long-poll waiters sleep here and are woken by ingest, so
        # /events/wait returns within ~1ms of an event instead of
        # polling every 250ms (measured ~200ms wake latency).
        self._cond = threading.Condition(self._lock)
        # Async waiters (FastAPI /events/wait) are woken via
        # call_soon_threadsafe so they do not occupy AnyIO's worker
        # thread pool (shared with all sync routes).
        self._async_waiters: set[tuple[asyncio.AbstractEventLoop,
                                       asyncio.Event]] = set()
        self._next_id = 1
        self._loaded = False
        self._file_stamp = None
        # Short-lived ingest idempotency: dedupe_key -> (ts, event_id).
        self._dedupe: dict[str, tuple[float, int]] = {}

    # -- persistence -------------------------------------------------
    def _stamp(self):
        return file_stamp(events_path(self.data_dir))

    def _ensure_loaded(self) -> None:
        # Panel-side deletes rewrite the file from another process;
        # reload the ring when the file changed under us so deleted
        # events never resurrect on the next rotation rewrite.
        if self._loaded and self._stamp() == self._file_stamp:
            return
        reloading = self._loaded
        self._loaded = True
        path = events_path(self.data_dir)
        if not path.is_file():
            if reloading:
                self._events.clear()
            self._file_stamp = None
            return
        try:
            lines = path.read_text(encoding="utf-8",
                                   errors="replace").splitlines()
        except OSError:
            return
        if reloading:
            self._events.clear()
        for line in lines[-self._events.maxlen:]:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and isinstance(
                    event.get("id"), int):
                self._events.append(event)
                self._next_id = max(self._next_id, event["id"] + 1)
        self._file_stamp = self._stamp()

    def _append_file(self, event: dict) -> None:
        path = events_path(self.data_dir)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            if path.stat().st_size > MAX_JSONL_BYTES:
                # Rewrite with just the ring buffer contents.
                tmp = atomic_tmp(path)
                with tmp.open("w", encoding="utf-8") as fh:
                    for item in self._events:
                        fh.write(json.dumps(item, ensure_ascii=False) + "\n")
                tmp.replace(path)
            self._file_stamp = self._stamp()
        except OSError:
            logger.exception("events: failed to persist event")

    def _drain_inbox(self) -> None:
        """Claim and ingest file-drop fallback lines.

        Each writer owns a unique file (or the legacy shared file);
        claiming via a unique ``.processing`` rename is atomic on
        NTFS, so two processes never drain the same line twice.
        """
        directory = inbox_dir(self.data_dir)
        candidates = [inbox_path(self.data_dir)]
        if directory.is_dir():
            try:
                candidates.extend(sorted(directory.glob("*.jsonl")))
            except OSError:
                pass
        for path in candidates:
            if not path.is_file() or path.stat().st_size == 0:
                continue
            processing = atomic_tmp(
                path.with_name(path.name + ".processing"))
            try:
                path.replace(processing)
            except OSError:
                continue
            try:
                lines = processing.read_text(
                    encoding="utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
            finally:
                try:
                    processing.unlink()
                except OSError:
                    pass
            for line in lines:
                try:
                    raw = json.loads(line)
                except ValueError:
                    continue
                if isinstance(raw, dict):
                    self._ingest_locked(raw, persist=True)

    # -- core --------------------------------------------------------
    @staticmethod
    def _dedupe_key(raw: dict) -> str | None:
        """Server-side idempotency key. Hooks send ``dedupe_key``
        explicitly; completion events from OpenCode also collapse
        session.idle and session.execution.succeeded (both mapped
        to opencode.session_idle) even for older plugins."""
        key = raw.get("dedupe_key")
        if isinstance(key, str) and key.strip():
            return key.strip()[:256]
        if raw.get("source") == "opencode" and raw.get("session_id"):
            etype = str(raw.get("type") or "")
            if etype in ("opencode.session_idle",
                         "opencode.session_error"):
                return f"{etype}|{raw['session_id']}"[:256]
        return None

    def _notify_async_waiters(self) -> None:
        """Wake asyncio waiters from any thread; caller holds _lock."""
        for loop, wake in list(self._async_waiters):
            if loop.is_closed():
                self._async_waiters.discard((loop, wake))
            else:
                try:
                    loop.call_soon_threadsafe(wake.set)
                except RuntimeError:
                    self._async_waiters.discard((loop, wake))

    def _prune_dedupe(self, now: float) -> None:
        for key, (ts, _) in list(self._dedupe.items()):
            if now - ts > DEDUPE_WINDOW:
                del self._dedupe[key]
        if len(self._dedupe) > DEDUPE_MAX_KEYS:
            oldest = sorted(self._dedupe.items(),
                            key=lambda kv: kv[1][0])
            for key, _ in oldest[:len(self._dedupe) - DEDUPE_MAX_KEYS]:
                del self._dedupe[key]

    def _ingest_locked(self, raw: dict, *, persist: bool
                       ) -> tuple[dict, bool]:
        """Return (event, deduped). Caller holds self._lock."""
        self._ensure_loaded()
        now = time.time()
        key = self._dedupe_key(raw)
        if key:
            hit = self._dedupe.get(key)
            if hit and now - hit[0] <= DEDUPE_WINDOW:
                prior = next((e for e in self._events
                              if e["id"] == hit[1]), None)
                return prior or {"id": hit[1]}, True
        self._prune_dedupe(now)
        payload = raw.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        payload_empty = bool(raw.get("payload_empty")) or not payload
        source = str(raw.get("source") or "unknown")[:64]
        session_id = (str(raw["session_id"])[:128]
                      if raw.get("session_id") else None)
        cwd = (str(raw["cwd"])[:512] if raw.get("cwd") else None)
        # Empty-payload hooks (e.g. WorkBuddy Stop) may get
        # session_id/cwd from the most recent notification for the
        # same source instead of leaving the event unattributable.
        context_fallback = None
        if payload_empty and (not session_id or not cwd):
            for prev in reversed(self._events):
                if (prev.get("source") == source
                        and str(prev.get("type") or "").endswith(
                            ".notification")
                        and (prev.get("session_id") or prev.get("cwd"))):
                    session_id = session_id or prev.get("session_id")
                    cwd = cwd or prev.get("cwd")
                    context_fallback = "recent_notification"
                    break
        event = {
            "id": self._next_id,
            "ts": float(raw.get("ts") or now),
            "source": source,
            "type": str(raw.get("type") or "event")[:64],
            "session_id": session_id,
            "cwd": cwd,
            "payload": payload,
            "payload_empty": payload_empty,
        }
        if context_fallback:
            event["context_fallback"] = context_fallback
        self._next_id += 1
        self._events.append(event)
        if key:
            self._dedupe[key] = (now, event["id"])
        if persist:
            self._append_file(event)
        self._cond.notify_all()
        self._notify_async_waiters()
        return event, False

    def ingest(self, raw: dict) -> dict:
        return self.ingest_event(raw)[0]

    def ingest_event(self, raw: dict) -> tuple[dict, bool]:
        with self._lock:
            self._drain_inbox()
            return self._ingest_locked(raw, persist=True)

    def _query_locked(self, since: int, source: str | None,
                      type: str | None, limit: int) -> list[dict]:
        out = [e for e in self._events
               if e["id"] > since
               and (not source or e["source"] == source)
               and (not type or e["type"] == type)]
        return out[-max(1, min(limit, MAX_EVENTS)):]

    def query(self, *, since: int = 0, source: str | None = None,
              type: str | None = None, limit: int = 100) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            self._drain_inbox()
            return self._query_locked(since, source, type, limit)

    def wait(self, *, since: int = 0, source: str | None = None,
             type: str | None = None, timeout: float = 60.0,
             limit: int = 100) -> list[dict]:
        """Block until an event newer than ``since`` exists or the
        timeout passes.  Ingest wakes waiters immediately; the inbox
        file-drop fallback is re-checked once a second (it has no
        in-process signal)."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            self._ensure_loaded()
            while True:
                self._drain_inbox()
                out = self._query_locked(since, source, type, limit)
                if out:
                    return out
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._cond.wait(timeout=min(remaining, 1.0))

    async def wait_async(self, *, since: int = 0,
                         source: str | None = None,
                         type: str | None = None,
                         timeout: float = 60.0,
                         limit: int = 100) -> list[dict]:
        """Async long-poll for /events/wait: no worker-thread slot."""
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()
        self._async_waiters.add((loop, wake))
        deadline = time.monotonic() + max(0.0, timeout)
        try:
            while True:
                wake.clear()
                with self._lock:
                    self._ensure_loaded()
                    self._drain_inbox()
                    out = self._query_locked(since, source, type, limit)
                if out:
                    return out
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                try:
                    await asyncio.wait_for(
                        wake.wait(), timeout=min(remaining, 1.0))
                except asyncio.TimeoutError:
                    pass
        finally:
            self._async_waiters.discard((loop, wake))

    def cursor_state(self, since: int) -> dict:
        """Is a client's event cursor still meaningful?

        Invalid when it points past the newest event (bus was reset
        / wrong server) or behind the ring buffer's oldest retained
        event (events were evicted before the client read them).
        Either way the client must resync from a snapshot instead of
        silently missing events."""
        with self._lock:
            self._ensure_loaded()
            self._drain_inbox()
            latest = self._events[-1]["id"] if self._events else 0
            oldest = self._events[0]["id"] if self._events else 0
            invalid = bool(since) and (
                since > latest or (oldest and since < oldest - 1))
            return {"cursor_invalid": invalid, "latest_id": latest,
                    "oldest_id": oldest}

    def latest_id(self) -> int:
        with self._lock:
            self._ensure_loaded()
            self._drain_inbox()
            return self._events[-1]["id"] if self._events else 0


bus = EventBus()


def read_recent(data_dir: Path | None = None, limit: int = 30) -> list[dict]:
    """Panel-side read: tail the JSONL file directly (the panel is a
    separate process from the service, the file is the shared truth).
    Newest first."""
    path = events_path(data_dir)
    if not path.is_file():
        return []
    try:
        # The JSONL grows to 8MB before rotation; only the tail is
        # needed, so seek instead of reading/parsing the whole file
        # on every panel refresh.  Grow the window until it holds
        # comfortably more lines than requested.
        size = path.stat().st_size
        window = 64 * 1024
        while True:
            start = max(0, size - window)
            with path.open("rb") as fh:
                fh.seek(start)
                raw = fh.read()
            lines = raw.decode("utf-8", errors="replace").splitlines()
            if start == 0 or len(lines) > limit * 2:
                break
            window *= 4
        if start > 0 and lines:
            lines = lines[1:]  # first line may be cut mid-way
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            out.append(event)
            if len(out) >= limit:
                break
    return out


def delete_events(data_dir: Path | None = None, event_ids=None,
                  clear_all: bool = False) -> int:
    """Owner-panel delete: rewrite events.jsonl without the given
    ids (or empty it). The service bus notices the file change and
    reloads, so deleted events stay deleted. Returns count."""
    path = events_path(data_dir)
    if not path.is_file():
        return 0
    wanted = None if clear_all else {
        int(i) for i in (event_ids or [])
        if str(i).lstrip("-").isdigit()}
    if wanted is not None and not wanted:
        return 0
    try:
        lines = path.read_text(encoding="utf-8",
                               errors="replace").splitlines()
    except OSError:
        return 0
    kept, deleted = [], 0
    for line in lines:
        if clear_all:
            deleted += 1
            continue
        try:
            event = json.loads(line)
        except ValueError:
            kept.append(line)
            continue
        if isinstance(event, dict) and event.get("id") in wanted:
            deleted += 1
        else:
            kept.append(line)
    if deleted:
        tmp = atomic_tmp(path)
        tmp.write_text("".join(l + "\n" for l in kept),
                       encoding="utf-8")
        tmp.replace(path)
    return deleted


# -- ingest rate limiting --------------------------------------------
_ingest_hits: dict[str, list[float]] = {}
_ingest_lock = threading.Lock()


def _ingest_rate_limited(ip: str, now: float) -> bool:
    with _ingest_lock:
        hits = [t for t in _ingest_hits.get(ip, [])
                if now - t < INGEST_RATE_WINDOW]
        hits.append(now)
        _ingest_hits[ip] = hits
        return len(hits) > INGEST_RATE_LIMIT


def make_router():
    """FastAPI router (service process only; see module import note)."""
    from fastapi import APIRouter, Depends, HTTPException, Query, Request

    from .security import is_loopback_ip, require_auth

    async def require_local_ingest(request: Request) -> None:
        # Hook scripts run on this machine: source is loopback
        # (bind 0.0.0.0/loopback) or the bind address itself
        # (connecting to the overlay address from the same host).
        # An overlay peer cannot forge either over TCP.
        ip = request.client.host if request.client else ""
        if _ingest_rate_limited(ip, time.monotonic()):
            raise HTTPException(status_code=429,
                                detail="event ingest rate limit exceeded")
        if not (is_loopback_ip(ip) or ip == settings.host):
            raise HTTPException(status_code=403, detail="forbidden")

    # Nested functions + postponed annotations: FastAPI resolves
    # `Request` from module globals, where it deliberately does not
    # exist (no FastAPI at import time).  Pin the real class.
    require_local_ingest.__annotations__["request"] = Request

    router = APIRouter()

    @router.post("/events/ingest",
                 dependencies=[Depends(require_local_ingest)])
    async def ingest_event(request: Request):
        body = await request.body()
        if len(body) > MAX_PAYLOAD_BYTES:
            raise HTTPException(status_code=413, detail="event too large")
        try:
            raw = json.loads(body or b"{}")
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail="event body must be JSON") from None
        if not isinstance(raw, dict):
            raise HTTPException(
                status_code=400,
                detail="event body must be a JSON object")
        source, etype = raw.get("source"), raw.get("type")
        if not (isinstance(source, str) and _NAME_RE.match(source)):
            raise HTTPException(status_code=400,
                                detail="invalid event source")
        if not (isinstance(etype, str) and _NAME_RE.match(etype)):
            raise HTTPException(status_code=400,
                                detail="invalid event type")
        if raw.get("payload") is not None and \
                not isinstance(raw["payload"], dict):
            raise HTTPException(status_code=400,
                                detail="event payload must be an object")
        event, deduped = bus.ingest_event(raw)
        logger.info("event id=%d source=%s type=%s deduped=%d "
                    "payload_empty=%d",
                    event["id"], event["source"], event["type"],
                    int(deduped), int(event.get("payload_empty", False)))
        return {"ok": True, "id": event["id"], "deduped": deduped}

    ingest_event.__annotations__["request"] = Request

    @router.get("/events", dependencies=[Depends(require_auth)])
    def list_events(since: int = Query(default=0, ge=0),
                    source: str | None = None,
                    type: str | None = None,
                    limit: int = Query(default=100, ge=1, le=MAX_EVENTS)):
        from . import state as state_mod
        state_mod.record_event_query("poll_events")
        events = bus.query(since=since, source=source, type=type,
                           limit=limit)
        return {"events": events, **bus.cursor_state(since)}

    @router.get("/events/wait", dependencies=[Depends(require_auth)])
    async def wait_events(since: int = Query(default=0, ge=0),
                          source: str | None = None,
                          type: str | None = None,
                          timeout: float = Query(default=60.0, ge=0,
                                                 le=300)):
        """Long-poll: return as soon as an event newer than ``since``
        exists, else after ``timeout`` seconds with an empty list.
        Pass the last seen id as ``since``; since=0 waits for the next
        event after the current latest.  Woken by ingest directly
        (condition variable), not by polling."""
        from . import state as state_mod
        state_mod.record_event_query("wait_events")
        if since == 0:
            since = bus.latest_id()
        events = await bus.wait_async(
            since=since, source=source, type=type, timeout=timeout)
        return {"events": events, **bus.cursor_state(since),
                "timed_out": not events}

    return router

"""Software event bus: the PC -> Agent direction.

Local software (via hook adapters, see adapters.py) reports events
such as "agent task finished" or "waiting for confirmation". Events
are kept in a ring buffer, appended to ``events.jsonl`` in the data
directory, and exposed to the Agent through query + long-poll
endpoints so it can wait for completion instead of polling
screenshots.

Ingest uses its own token (``ingest-token.txt`` in the data
directory), never the main control token: a hook script only needs
permission to report an event, not to operate the machine. The
ingest route is exempt from the IP allowlist because hooks run on
this same machine and may source from the bind address itself; the
ingest token plus rate limiting guard it instead.

Delivery fallback: if a hook cannot reach the HTTP ingest endpoint
(for example it runs inside the host app's sandbox), it appends one
JSON line to ``events-inbox.jsonl`` in the data directory and the
bus drains that file on the next query/wait.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path

# No FastAPI import at module level: the desktop panel imports this
# module (read_recent) in the GUI process, and dragging the whole
# FastAPI stack in made the first click on the 监听 page stall for
# ~0.4s.  The router is built by make_router() in the service only.
from .core import logger, settings

MAX_EVENTS = 1000
MAX_PAYLOAD_BYTES = 256 * 1024
MAX_JSONL_BYTES = 8 * 1024 * 1024
INGEST_RATE_LIMIT = 240          # accepted+rejected per IP per minute
INGEST_RATE_WINDOW = 60.0
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


def events_path(data_dir: Path | None = None) -> Path:
    return (data_dir or settings.data_dir) / "events.jsonl"


def inbox_path(data_dir: Path | None = None) -> Path:
    return (data_dir or settings.data_dir) / "events-inbox.jsonl"


def ingest_token_path(data_dir: Path | None = None) -> Path:
    return (data_dir or settings.data_dir) / "ingest-token.txt"


def get_or_create_ingest_token(data_dir: Path | None = None) -> str:
    path = ingest_token_path(data_dir)
    if path.is_file():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return token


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
        self._next_id = 1
        self._loaded = False

    # -- persistence -------------------------------------------------
    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        path = events_path(self.data_dir)
        if not path.is_file():
            return
        try:
            lines = path.read_text(encoding="utf-8",
                                   errors="replace").splitlines()
        except OSError:
            return
        for line in lines[-self._events.maxlen:]:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and isinstance(event.get("id"), int):
                self._events.append(event)
                self._next_id = max(self._next_id, event["id"] + 1)

    def _append_file(self, event: dict) -> None:
        path = events_path(self.data_dir)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            if path.stat().st_size > MAX_JSONL_BYTES:
                # Rewrite with just the ring buffer contents.
                tmp = path.with_suffix(".jsonl.tmp")
                with tmp.open("w", encoding="utf-8") as fh:
                    for item in self._events:
                        fh.write(json.dumps(item, ensure_ascii=False) + "\n")
                tmp.replace(path)
        except OSError:
            logger.exception("events: failed to persist event")

    def _drain_inbox(self) -> None:
        """Ingest file-drop fallback lines written by hook scripts."""
        path = inbox_path(self.data_dir)
        if not path.is_file() or path.stat().st_size == 0:
            return
        processing = path.with_suffix(".jsonl.processing")
        try:
            path.replace(processing)
        except OSError:
            return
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
    def _ingest_locked(self, raw: dict, *, persist: bool) -> dict:
        self._ensure_loaded()
        payload = raw.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        event = {
            "id": self._next_id,
            "ts": float(raw.get("ts") or time.time()),
            "source": str(raw.get("source") or "unknown")[:64],
            "type": str(raw.get("type") or "event")[:64],
            "session_id": (str(raw["session_id"])[:128]
                           if raw.get("session_id") else None),
            "cwd": (str(raw["cwd"])[:512] if raw.get("cwd") else None),
            "payload": payload,
        }
        self._next_id += 1
        self._events.append(event)
        if persist:
            self._append_file(event)
        self._cond.notify_all()
        return event

    def ingest(self, raw: dict) -> dict:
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
    from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

    from .security import require_token

    async def require_ingest_token(
        request: Request,
        x_ingest_token: str | None = Header(
            default=None, alias="X-FastMesh-Ingest-Token"),
    ) -> None:
        ip = request.client.host if request.client else ""
        if _ingest_rate_limited(ip, time.monotonic()):
            raise HTTPException(status_code=429,
                                detail="event ingest rate limit exceeded")
        expected = get_or_create_ingest_token()
        if (not x_ingest_token
                or not secrets.compare_digest(x_ingest_token, expected)):
            raise HTTPException(status_code=401, detail="unauthorized")

    # Nested functions + postponed annotations: FastAPI resolves
    # `Request` from module globals, where it deliberately does not
    # exist (no FastAPI at import time).  Pin the real class.
    require_ingest_token.__annotations__["request"] = Request

    router = APIRouter()

    @router.post("/events/ingest",
                 dependencies=[Depends(require_ingest_token)])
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
        event = bus.ingest(raw)
        logger.info("event id=%d source=%s type=%s",
                    event["id"], event["source"], event["type"])
        return {"ok": True, "id": event["id"]}

    ingest_event.__annotations__["request"] = Request

    @router.get("/events", dependencies=[Depends(require_token)])
    def list_events(since: int = Query(default=0, ge=0),
                    source: str | None = None,
                    type: str | None = None,
                    limit: int = Query(default=100, ge=1, le=MAX_EVENTS)):
        events = bus.query(since=since, source=source, type=type,
                           limit=limit)
        return {"events": events, **bus.cursor_state(since)}

    @router.get("/events/wait", dependencies=[Depends(require_token)])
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
        if since == 0:
            since = bus.latest_id()
        events = await asyncio.to_thread(
            bus.wait, since=since, source=source, type=type,
            timeout=timeout)
        return {"events": events, **bus.cursor_state(since),
                "timed_out": not events}

    return router

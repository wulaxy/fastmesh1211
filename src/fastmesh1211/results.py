"""Server-side result store: keep heavy JSON/screenshots out of
the model context.

Large observe payloads and screenshots can be saved on the PC and
replaced in the reply by a compact summary + ``result_id``; fetch
the full payload later with ``GET /results/{result_id}`` only when
a detail is actually needed. Results are short-lived, bounded
(entries/bytes) and readable only by the agent that created them.
"""
from __future__ import annotations

import hashlib
import threading
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .security import identity_from_request, require_auth

router = APIRouter()

RESULT_TTL_SECONDS = 600.0
MAX_RESULTS = 128
MAX_RESULT_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 48 * 1024 * 1024

_lock = threading.Lock()
_results: dict[str, dict] = {}
_order: list[str] = []
_total_bytes = 0


def _prune_locked(now: float) -> None:
    global _total_bytes
    dead = [rid for rid, r in _results.items() if r["expires"] <= now]
    for rid in dead:
        rec = _results.pop(rid, None)
        if rec is not None:
            _total_bytes -= rec["size"]
            try:
                _order.remove(rid)
            except ValueError:
                pass


def put_result(kind: str, payload, *, content_type: str = "application/json",
               agent_id: str | None = None) -> dict:
    """Store a result; returns {result_id, bytes, expires_in}."""
    global _total_bytes
    if isinstance(payload, (bytes, bytearray)):
        raw = bytes(payload)
        stored = raw
    else:
        import json
        raw = json.dumps(payload, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
        stored = payload
    if len(raw) > MAX_RESULT_BYTES:
        raise HTTPException(status_code=413, detail={
            "code": "RESULT_TOO_LARGE",
            "message": f"result is {len(raw)} bytes (max {MAX_RESULT_BYTES})",
            "retryable": False,
            "recovery": "request a smaller slice (filters / lower "
                        "max_elements / roi crop)"})
    now = time.time()
    rid = "res_" + uuid.uuid4().hex[:16]
    rec = {
        "kind": kind,
        "payload": stored,
        "content_type": content_type,
        "agent_id": agent_id,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
        "created": now,
        "expires": now + RESULT_TTL_SECONDS,
    }
    with _lock:
        _prune_locked(now)
        _results[rid] = rec
        _order.append(rid)
        _total_bytes += len(raw)
        while len(_order) > MAX_RESULTS or (
                _total_bytes > MAX_TOTAL_BYTES and len(_order) > 1):
            old = _order.pop(0)
            gone = _results.pop(old, None)
            if gone is not None:
                _total_bytes -= gone["size"]
    return {"result_id": rid, "bytes": len(raw),
            "sha256": rec["sha256"],
            "expires_in": int(RESULT_TTL_SECONDS)}


def get_result(result_id: str, *,
               agent_id: str | None = None) -> dict | None:
    with _lock:
        _prune_locked(time.time())
        rec = _results.get(result_id)
        if not rec:
            return None
        if rec["agent_id"] is not None and rec["agent_id"] != agent_id:
            return None
        return dict(rec)


def count_results() -> int:
    with _lock:
        _prune_locked(time.time())
        return len(_results)


def _reset_for_tests() -> None:
    global _total_bytes
    with _lock:
        _results.clear()
        _order.clear()
        _total_bytes = 0


@router.get("/results/{result_id}", dependencies=[Depends(require_auth)])
def get_result_route(result_id: str, request: Request = None):
    """Fetch a stored result by id (JSON payload or screenshot
    bytes). Results expire after 10 minutes and are visible only
    to the agent that created them."""
    identity = identity_from_request(request) if request is not None \
        else None
    rec = get_result(result_id, agent_id=identity.agent_id
                     if identity else None)
    if rec is None:
        raise HTTPException(status_code=404, detail={
            "code": "RESULT_NOT_FOUND",
            "message": f"result {result_id!r} not found or expired",
            "retryable": False,
            "reobserve_required": True,
            "recovery": "re-run the observation/screenshot (results "
                        "live 10 minutes); never reuse stale ids"})
    if rec["content_type"] == "application/json":
        return JSONResponse(rec["payload"])
    return Response(content=rec["payload"],
                    media_type=rec["content_type"])

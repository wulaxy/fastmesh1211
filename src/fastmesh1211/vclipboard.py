"""Per-agent virtual text clipboard (0.10.43).

Each agent has its own server-side text slot, independent of the
owner's Windows clipboard: agents read/write/clear ONLY their own
slot, so parallel agents never fight over the system clipboard
and the owner's copied content is never clobbered by routine
agent work. The system clipboard is touched only at the edges:
``copy_reply`` captures from it then restores the owner's
content (existing guard) and also stores into the caller's
virtual slot; ``paste`` types the virtual text into the focused
window via a temporary system-clipboard swap with restore
(``clipboard.type_via_clipboard``).

Persistent across restarts (``virtual-clipboards.json`` in the
data dir, mtime-reloaded like mailbox/agents so the panel can
view/clear). Owner panel sees a redacted preview + char count
per agent and can clear; full text never crosses the panel
bridge. Timeline/operation summaries carry char counts only.
Capability: ``clipboard`` gates the slot; paste additionally
needs ``desktop_gui``. Size limit keeps it a clipboard, not a
file store.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from . import clipboard
from .core import logger, settings
from .mailbox import redact_body
from .security import identity_from_request, require_token

MAX_CHARS = 131072  # 128k chars; a clipboard, not a file store
PREVIEW_CHARS = 120

AUTH = [Depends(require_token)]


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, UTC).isoformat()


class VirtualClipboardStore:
    """virtual-clipboards.json: {agent_id: {text, updated_at}}.
    Service and panel both write (panel clears), so reload on
    mtime change, same pattern as mailbox."""

    def __init__(self, data_dir=None, clock=time.time):
        self._dir = data_dir
        self._clock = clock
        self._lock = threading.RLock()
        self._slots: dict[str, dict] = {}
        self._loaded = False
        self._mtime = None

    @property
    def _path(self):
        base = self._dir if self._dir is not None else settings.data_dir
        return base / "virtual-clipboards.json"

    def _ensure_loaded(self) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except Exception:
            mtime = None
        if self._loaded and mtime == self._mtime:
            return
        self._loaded = True
        self._mtime = mtime
        self._slots = {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return
        rows = raw.get("slots") if isinstance(raw, dict) else None
        if isinstance(rows, dict):
            self._slots = {
                str(k): v for k, v in rows.items()
                if isinstance(v, dict) and isinstance(v.get("text"), str)}

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(
                {"slots": self._slots}, ensure_ascii=False),
                encoding="utf-8")
            tmp.replace(self._path)
            try:
                self._mtime = self._path.stat().st_mtime
            except Exception:
                pass
        except Exception:
            logger.exception("vclipboard: failed to persist")

    def get(self, agent_id: str) -> dict:
        with self._lock:
            self._ensure_loaded()
            row = self._slots.get(agent_id) or {}
            text = row.get("text") or ""
            return {"agent_id": agent_id, "text": text,
                    "chars": len(text),
                    "updated_at": _iso(row.get("updated_at"))}

    def set(self, agent_id: str, text: str) -> dict:
        text = str(text or "")
        if len(text) > MAX_CHARS:
            raise HTTPException(413, detail={
                "ok": False, "code": "VCLIPBOARD_TOO_LARGE",
                "message": f"virtual clipboard limit is "
                           f"{MAX_CHARS} chars"})
        with self._lock:
            self._ensure_loaded()
            if text:
                self._slots[agent_id] = {
                    "text": text, "updated_at": self._clock()}
            else:
                self._slots.pop(agent_id, None)
            self._save_locked()
            return {"agent_id": agent_id, "chars": len(text),
                    "updated_at": _iso(self._clock()) if text else None}

    def clear(self, agent_id: str) -> dict:
        with self._lock:
            self._ensure_loaded()
            existed = self._slots.pop(agent_id, None) is not None
            self._save_locked()
            return {"agent_id": agent_id, "cleared": existed,
                    "chars": 0}

    def preview(self, agent_id: str) -> dict:
        """Panel view: redacted preview + counts, never full text."""
        row = self.get(agent_id)
        text = row["text"]
        clean, redacted = redact_body(text[:PREVIEW_CHARS])
        return {"chars": row["chars"],
                "preview": clean,
                "preview_truncated": len(text) > PREVIEW_CHARS,
                "redacted": redacted,
                "updated_at": row["updated_at"]}


store = VirtualClipboardStore()


class VirtualSet(BaseModel):
    text: str = Field(default="", max_length=MAX_CHARS + 1)


class VirtualPaste(BaseModel):
    expected_epoch: int | None = None


router = APIRouter()


@router.get("/clipboard/virtual", dependencies=AUTH)
def virtual_get(request: Request):
    identity = identity_from_request(request)
    return {"ok": True, **store.get(identity.agent_id)}


@router.post("/clipboard/virtual", dependencies=AUTH)
def virtual_set(req: VirtualSet, request: Request):
    identity = identity_from_request(request)
    return {"ok": True, **store.set(identity.agent_id, req.text)}


@router.delete("/clipboard/virtual", dependencies=AUTH)
def virtual_clear(request: Request):
    identity = identity_from_request(request)
    return {"ok": True, **store.clear(identity.agent_id)}


def _gated():
    from .gui import GATED
    return GATED


@router.post("/clipboard/virtual/paste", dependencies=_gated())
def virtual_paste(req: VirtualPaste, request: Request):
    """Type own virtual text into the focused window via a
    temporary system-clipboard swap; owner's clipboard is
    restored by type_via_clipboard. Needs desktop_gui too.
    GATED = auth + GUI serial + takeover lock, same as /gui/*."""
    identity = identity_from_request(request)
    if not identity.has("desktop_gui"):
        raise HTTPException(403, detail={
            "ok": False, "code": "CAPABILITY_DENIED",
            "message": "paste needs desktop_gui capability"})
    from . import activity
    activity.check_epoch(req.expected_epoch)
    text = store.get(identity.agent_id)["text"]
    if not text:
        raise HTTPException(409, detail={
            "ok": False, "code": "VCLIPBOARD_EMPTY",
            "message": "virtual clipboard is empty"})
    from .gui import _input
    _input(lambda: clipboard.type_via_clipboard(text))
    return {"ok": True, "chars": len(text), "method": "clipboard",
            "owner_clipboard_restored": True}

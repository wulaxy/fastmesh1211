"""Device-binding registration: the only way in.

An unknown overlay device (Tailscale node) can only file a
pending registration request here — it gets no access beyond
that. The owner approves in the panel (binds source IP ->
agent + identity-card capabilities), rejects (cooldown before
it may ask again), or ignores it. After approval, requests
from that source IP authenticate as the agent (see
``AgentStore.authenticate_device``). Nothing is ever
auto-bound: existing agents are not bound until the owner
approves a pending request in the panel.

Pending requests live in ``device_pending.json`` written by the
service process (the panel only reads it; approvals/rejections
are registry writes in ``agents.json``). Entries whose IP
became bound or rejected are pruned on the next
registration/read, so the two processes never write the same
file.
"""
from __future__ import annotations

import json
import threading
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .agents import agent_store, is_overlay_ip, presence_store, sanitize_device_name
from .core import logger, settings

# Spam guards: one pending row per source IP, a hard cap on rows,
# a per-IP registration budget, and week-old requests expire.
MAX_PENDING = 20
PENDING_TTL_SECONDS = 7 * 24 * 3600
REGISTER_LIMIT = 30           # per IP per window
REGISTER_WINDOW = 3600.0
REJECT_COOLDOWN_SECONDS = 24 * 3600


def rejection_active(ip: str, now: float | None = None) -> bool:
    """Owner rejection still inside its cooldown window."""
    row = agent_store.device_rejection(ip)
    if row is None:
        return False
    now = time.time() if now is None else now
    return now - float(row.get("rejected_ts") or 0) \
        < REJECT_COOLDOWN_SECONDS


class DevicePendingStore:
    """Service-written pending registration requests."""

    def __init__(self, data_dir=None):
        self._dir = data_dir
        self._lock = threading.RLock()
        self._data: dict = {"pending": {}}
        self._loaded = False
        self._mtime = None
        self._register_hits: dict[str, list[float]] = {}

    @property
    def _path(self):
        base = self._dir if self._dir is not None else settings.data_dir
        return base / "device_pending.json"

    def _ensure_loaded(self) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except Exception:
            mtime = None
        if self._loaded and mtime == self._mtime:
            return
        self._loaded = True
        self._mtime = mtime
        data = {"pending": {}}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        if isinstance(raw, dict) and isinstance(
                raw.get("pending"), dict):
            data["pending"] = {
                str(k): v for k, v in raw["pending"].items()
                if isinstance(v, dict)}
        self._data = data

    def _save_locked(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False),
                       encoding="utf-8")
        tmp.replace(self._path)
        try:
            self._mtime = self._path.stat().st_mtime
        except Exception:
            pass

    def _prune_locked(self, now: float) -> bool:
        """Drop expired rows and rows the owner already decided
        (bound or rejected in the registry). Returns changed."""
        pending = self._data.setdefault("pending", {})
        changed = False
        for ip in list(pending):
            row = pending[ip]
            if now - float(row.get("last_seen_at") or 0) \
                    > PENDING_TTL_SECONDS \
                    or agent_store.device_binding(ip) is not None \
                    or rejection_active(ip, now):
                del pending[ip]
                changed = True
        return changed

    def rate_limited(self, ip: str, now: float) -> bool:
        with self._lock:
            hits = [t for t in self._register_hits.get(ip, [])
                    if now - t < REGISTER_WINDOW]
            self._register_hits[ip] = hits
            return len(hits) >= REGISTER_LIMIT

    def register(self, ip: str, device_name: str = "",
                 claimed_agent_id: str = "",
                 now: float | None = None) -> dict:
        """Create/refresh the pending row for this source IP.
        Raises ValueError('pending_full') at the row cap."""
        now = time.time() if now is None else now
        with self._lock:
            self._ensure_loaded()
            self._register_hits.setdefault(ip, []).append(now)
            changed = self._prune_locked(now)
            pending = self._data.setdefault("pending", {})
            row = pending.get(ip)
            if row is None:
                if len(pending) >= MAX_PENDING:
                    if changed:
                        self._save_locked()
                    raise ValueError("pending_full")
                row = {"device_name": sanitize_device_name(
                           device_name),
                       "claimed_agent_id": str(
                           claimed_agent_id or "")[:64],
                       "first_seen_at": now,
                       "last_seen_at": now, "count": 1}
                pending[ip] = row
                changed = True
            else:
                row["last_seen_at"] = now
                row["count"] = int(row.get("count") or 0) + 1
                if device_name:
                    row["device_name"] = sanitize_device_name(
                        device_name)
                if claimed_agent_id:
                    row["claimed_agent_id"] = str(
                        claimed_agent_id)[:64]
                changed = True
            if changed:
                self._save_locked()
            return {"ip": ip, **self._public(row)}

    @staticmethod
    def _public(row: dict) -> dict:
        from .agents import _iso
        return {"device_name": row.get("device_name") or "",
                "claimed_agent_id": row.get("claimed_agent_id")
                or "",
                "first_seen_at": _iso(row.get("first_seen_at")),
                "last_seen_at": _iso(row.get("last_seen_at")),
                "count": int(row.get("count") or 0)}

    def get(self, ip: str) -> dict | None:
        with self._lock:
            self._ensure_loaded()
            row = self._data.get("pending", {}).get(ip)
            return {"ip": ip, **self._public(row)} if row else None

    def list_pending(self) -> list[dict]:
        """Panel view (read-only here; pruning is best-effort and
        only persisted by the service on register)."""
        now = time.time()
        with self._lock:
            self._ensure_loaded()
            rows = []
            for ip, row in sorted(
                    self._data.get("pending", {}).items()):
                if now - float(row.get("last_seen_at") or 0) \
                        > PENDING_TTL_SECONDS \
                        or agent_store.device_binding(ip) is not None \
                        or rejection_active(ip, now):
                    continue
                rows.append({"ip": ip, **self._public(row)})
            return rows


pending_store = DevicePendingStore()

router = APIRouter()


class DeviceRegister(BaseModel):
    device_name: str = Field(default="", max_length=128)
    agent_id: str = Field(default="", max_length=64)


def _client_ip(request: Request) -> str:
    # Source address of the TCP connection only. Forwarded-for
    # headers are never trusted: the binding key must be the
    # overlay-authenticated peer, not a self-report.
    return request.client.host if request.client else ""


@router.post("/device/register")
def device_register(request: Request, body: DeviceRegister):
    """File a pending device-binding request. The ONLY thing an
    unknown device can do; approval is owner-panel only."""
    ip = _client_ip(request)
    if not is_overlay_ip(ip):
        raise HTTPException(status_code=403, detail={
            "ok": False, "code": "DEVICE_NOT_OVERLAY",
            "message": "device binding requires an overlay source",
            "instruction": "设备绑定只接受内网（Tailscale/局域网）"
                           "来源。先加入内网，再重新申请。"})
    binding = agent_store.device_binding(ip)
    if binding is not None:
        # Owner may have renamed the device in Tailscale; a bound
        # re-register refreshes the stored display name.
        agent_store.update_device_name(ip, body.device_name)
        binding = agent_store.device_binding(ip) or binding
        identity = agent_store.authenticate_device(ip)
        return {"ok": True, "status": "bound",
                "agent_id": binding.get("agent_id"),
                "device_name": binding.get("device_name") or "",
                "active": identity is not None,
                "instruction": "这台设备已绑定，直接连接即可。"}
    rejection = agent_store.device_rejection(ip)
    if rejection is not None:
        rejected_ts = float(rejection.get("rejected_ts") or 0)
        if time.time() - rejected_ts < REJECT_COOLDOWN_SECONDS:
            raise HTTPException(status_code=403, detail={
                "ok": False, "code": "DEVICE_REJECTED",
                "message": "device binding rejected by owner",
                "instruction": "主人已拒绝这台设备的绑定申请。"
                               "请主人到面板「Agent 与接入」页"
                               "解除拒绝后再申请，不要反复重试。"})
        # Cooldown over: fall through and let it ask again.
    now = time.monotonic()
    if pending_store.rate_limited(ip, now):
        raise HTTPException(status_code=429, detail={
            "ok": False, "code": "DEVICE_REGISTER_RATE_LIMITED",
            "message": "too many registration requests",
            "instruction": "申请太频繁，歇一会儿再试。已提交的"
                           "申请主人能在面板看到，不用重复发。"})
    try:
        row = pending_store.register(
            ip, device_name=body.device_name,
            claimed_agent_id=body.agent_id)
    except ValueError:
        raise HTTPException(status_code=429, detail={
            "ok": False, "code": "DEVICE_PENDING_FULL",
            "message": "too many pending device requests",
            "instruction": "待批准的设备申请已满，请主人先在面板"
                           "处理已有申请。"}) from None
    logger.info("audit device_pending ip=%s name=%s claimed=%s",
                ip, row["device_name"], row["claimed_agent_id"])
    presence_store.audit("device_pending",
                         row["claimed_agent_id"], f"ip={ip}")
    return {"ok": True, "status": "pending", **row,
            "instruction": "申请已提交。等主人在面板「Agent 与接入」"
                           "页批准绑定后直接连接。"
                           "批准前没有任何访问权限。"}


@router.get("/device/status")
def device_status(request: Request):
    """Own-device binding state (bound / pending / rejected /
    unknown). Reveals only the caller's own source-IP row."""
    ip = _client_ip(request)
    if not is_overlay_ip(ip):
        return {"ok": True, "status": "not_overlay", "ip": ip}
    binding = agent_store.device_binding(ip)
    if binding is not None:
        # Owner may have renamed the device in Tailscale; a bound
        # re-register refreshes the stored display name.
        agent_store.update_device_name(ip, body.device_name)
        binding = agent_store.device_binding(ip) or binding
        identity = agent_store.authenticate_device(ip)
        return {"ok": True, "status": "bound", "ip": ip,
                "agent_id": binding.get("agent_id"),
                "device_name": binding.get("device_name") or "",
                "active": identity is not None}
    if agent_store.device_rejection(ip) is not None:
        return {"ok": True, "status": "rejected", "ip": ip}
    if pending_store.get(ip) is not None:
        return {"ok": True, "status": "pending", "ip": ip}
    return {"ok": True, "status": "unknown", "ip": ip}

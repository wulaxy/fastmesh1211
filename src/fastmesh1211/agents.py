"""Multi-agent identity registry, presence facts and GUI lease.

Identity comes from the owner-bound overlay device, never from
self-report and never from a shared secret: the owner approves a
device in the panel (binds its overlay source IP -> agent +
identity-card capabilities), and requests from that source IP
authenticate as the agent (``auth_method=device``). Unknown
devices can only file a pending registration request
(``device_pending.json``, service-written, see device.py);
nothing is auto-bound, and approval / rejection / unbinding /
identity-card editing are owner-panel only — no HTTP route
grants them, whatever the ``agent_admin`` capability says (that
capability only covers non-identity admin such as toggling
listener adapters).

Identity card (0.10.35): editable display name, per-agent
capability checkboxes (authoritative, enforced before
execution), optional expiry and IP binding.

Presence is facts only — last request time, current task, GUI
lease holder. No heartbeat, no fake "online": these agents are
not resident processes, so the server only reports what it
observed. Presence/lease/counters live in ``presence.json``
written by the service process; the registry is written by the
panel and read by the service with mtime reload, so an unbind /
revoke takes effect without a restart and the two processes
never write the same file.
"""
from __future__ import annotations

import ipaddress
import json
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime

from .core import logger, settings

TIERS = ("operate", "readonly")
# Identity-card capability checkboxes (0.10.35). The stored dict is
# authoritative; tier only supplies defaults for agents created
# before/without explicit capabilities. operate = everything on
# (preserves pre-0.10.35 behaviour, incl. adapter toggling under
# agent_admin); readonly = file_read + intent_l1 only (mutating L1
# intents additionally need desktop_gui, L2 needs intent_l2, L3
# needs l3_request — so readonly behaviour is preserved too).
CAPABILITIES = ("desktop_gui", "exec", "file_read", "file_write",
                "clipboard", "intent_l1", "intent_l2",
                "l3_request", "agent_admin")
CAPABILITY_LABELS = {
    "desktop_gui": "桌面 GUI", "exec": "执行命令",
    "file_read": "读文件", "file_write": "写文件",
    "clipboard": "剪贴板", "intent_l1": "意图 L1",
    "intent_l2": "意图 L2", "l3_request": "请求 L3 确认",
    "agent_admin": "Agent 管理（监听配置）",
}
OWNER_ID = "owner"
# Historical owner id of pre-multi-agent tasks/operations.
# Display only: it can never authenticate, receive mail or be
# created as an agent.
HISTORY_ID = "legacy"
HISTORY_DISPLAY = "历史身份"
LEASE_IDLE_SECONDS = 300.0
_AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9\-_]{0,63}$")
MAX_AUDIT = 500

# Restrained distinguishing colours; the name text always accompanies
# the dot (colour alone never carries identity).
DEFAULT_COLORS = ("#2563eb", "#5b8a72", "#8a7a5b", "#7a5b8a",
                  "#5b7a8a", "#8a5b6e")


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, UTC).isoformat()



# Explicit overlay/LAN ranges. NOT ipaddress.is_private: that
# also covers documentation/benchmarking ranges (203.0.113.0/24
# etc.) which must never be trusted as a device identity.
_OVERLAY_NETS = tuple(ipaddress.ip_network(n) for n in (
    "100.64.0.0/10",    # Tailscale IPv4 (CGNAT)
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # RFC1918 LAN
    "127.0.0.0/8",      # loopback
    "fd7a:115c:a1e0::/48",  # Tailscale IPv6
    "fc00::/7",         # ULA
    "::1/128",          # loopback v6
))


def is_overlay_ip(value: str | None) -> bool:
    """True for overlay/LAN/loopback source addresses — the only
    sources device binding trusts. A public source can never
    register or use a binding, whatever the panel says: the
    binding key is only meaningful inside the overlay."""
    try:
        ip = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return False
    return any(ip.version == net.version and ip in net
               for net in _OVERLAY_NETS)


def sanitize_device_name(value: object) -> str:
    """Self-reported device label for the panel pending list:
    display only, never authorization. Strip control chars and
    cap length so a pending request cannot spoof panel layout."""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:64]


def normalize_tier(tier: str | None) -> str:
    value = str(tier or "operate").strip().lower()
    if value == "operator":  # design-doc spelling
        value = "operate"
    return value if value in TIERS else "readonly"


def default_capabilities(tier: str | None) -> dict:
    if normalize_tier(tier) == "readonly":
        return {c: c in ("file_read", "intent_l1")
                for c in CAPABILITIES}
    return {c: True for c in CAPABILITIES}


def normalize_capabilities(tier: str | None,
                           caps: object = None) -> dict:
    """Stored checkboxes win; missing keys fall back to the tier
    default so pre-0.10.35 registry rows keep their behaviour."""
    out = default_capabilities(tier)
    if isinstance(caps, dict):
        for key in CAPABILITIES:
            if key in caps:
                out[key] = bool(caps[key])
    return out


def _parse_expiry(value: object) -> float | None:
    """Epoch seconds, ISO string, or None/'' = never expires."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        return float(value) or None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text) or None
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(
            text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"invalid expiry: {text!r}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _parse_ips(value: object) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        parts = re.split(r"[\s,;]+", value)
    elif isinstance(value, (list, tuple)):
        parts = [str(v) for v in value]
    else:
        raise ValueError("allowed_ips must be a list or string")
    out = []
    for part in parts:
        ip = part.strip()
        if ip and ip not in out:
            out.append(ip[:64])
    return out[:32]


def capability_for_route(method: str, path: str) -> str | None:
    """Route -> required capability (None = observation / task
    management / mailbox, allowed for every authenticated agent).
    Enforced in ProtocolMiddleware BEFORE execution."""
    method = method.upper()
    if path in ("/exec", "/exec/stream", "/system/process-kill"):
        return "exec"
    if path.startswith("/events/adapters/") and method == "POST":
        return "agent_admin"
    if path == "/gui/clipboard" or path.startswith("/clipboard/virtual"):
        return "clipboard"
    if method == "GET" and path in (
            "/files/download", "/files/download-archive",
            "/files/list", "/files/stat", "/files/text-read"):
        return "file_read"
    if path.startswith("/files/upload") or \
            path == "/files/text-write":
        return "file_write"
    if method in ("POST", "PUT", "PATCH", "DELETE") and (
            re.match(r"^/gui/(click|type|key|move|scroll|drag|"
                     r"focus|launch|sequence|window-action|"
                     r"window-close|request-resume)$", path)
            or re.match(r"^/gui/element/(click|focus)$", path)
            or re.match(r"^/act(/sequence)?$", path)):
        return "desktop_gui"
    return None


@dataclass(frozen=True)
class Identity:
    agent_id: str
    display_name: str
    tier: str = "operate"
    color: str = "#64748b"
    capabilities: dict | None = None
    expires_at: float | None = None
    allowed_ips: tuple = ()
    # How this request proved itself: always "device"
    # (owner-bound overlay source IP). Audit/display only —
    # capabilities and L3 rules are identical for every agent.
    auth_method: str = "device"

    @property
    def readonly(self) -> bool:
        return self.tier == "readonly"

    def has(self, capability: str) -> bool:
        caps = self.capabilities
        if caps is None:
            caps = default_capabilities(self.tier)
        return bool(caps.get(capability))

    def public(self) -> dict:
        return {"agent_id": self.agent_id,
                "display_name": self.display_name,
                "tier": self.tier,
                "auth_method": self.auth_method,
                "color": self.color,
                "capabilities": normalize_capabilities(
                    self.tier, self.capabilities),
                "expires_at": _iso(self.expires_at),
                "allowed_ips": list(self.allowed_ips)}




class AgentStore:
    """Registry of agents + device bindings + audit.

    Written by the panel; the service only reads (mtime
    reload), so bind/unbind/revoke apply immediately."""

    def __init__(self, data_dir=None):
        self._dir = data_dir
        self._lock = threading.RLock()
        self._data: dict = {"agents": {}, "audit": [],
                            "device_bindings": {},
                            "device_rejected": {}}
        self._loaded = False
        self._mtime = None

    @property
    def _path(self):
        base = self._dir if self._dir is not None else settings.data_dir
        return base / "agents.json"

    def _ensure_loaded(self) -> None:
        try:
            mtime = self._path.stat().st_mtime
        except Exception:
            mtime = None
        if self._loaded and mtime == self._mtime:
            return
        self._loaded = True
        self._mtime = mtime
        data = {"agents": {}, "audit": [],
                "device_bindings": {}, "device_rejected": {}}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        if isinstance(raw, dict):
            if isinstance(raw.get("agents"), dict):
                data["agents"] = {
                    k: v for k, v in raw["agents"].items()
                    if isinstance(v, dict)}
                # Migration: drop removed credential fields so
                # the next panel save persists a clean registry
                # (identities, capabilities and device bindings
                # are kept untouched).
                for agent in data["agents"].values():
                    agent.pop("tokens", None)
            if isinstance(raw.get("audit"), list):
                data["audit"] = [a for a in raw["audit"]
                                  if isinstance(a, dict)]
            for key in ("device_bindings", "device_rejected"):
                if isinstance(raw.get(key), dict):
                    data[key] = {
                        str(k): v for k, v in raw[key].items()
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

    def _audit_locked(self, event: str, agent_id: str = "",
                      detail: str = "") -> None:
        self._data["audit"].append({
            "at": _now(), "event": event, "agent_id": agent_id,
            "actor": "owner", "detail": detail[:200]})
        del self._data["audit"][:-MAX_AUDIT]

    # ---------------------------------------------------------- agents
    def create_agent(self, agent_id: str, display_name: str,
                     tier: str = "operate",
                     color: str = "",
                     capabilities: dict | None = None,
                     expires_at=None,
                     allowed_ips=None) -> dict:
        agent_id = str(agent_id or "").strip().lower()
        if not _AGENT_ID_RE.match(agent_id) or agent_id in (
                HISTORY_ID, OWNER_ID, "all"):
            raise ValueError("agent_id must be a lowercase slug "
                             "(a-z, 0-9, -, _), not a reserved id")
        with self._lock:
            self._ensure_loaded()
            if agent_id in self._data["agents"]:
                raise ValueError(f"agent already exists: {agent_id}")
            if not color:
                color = DEFAULT_COLORS[
                    len(self._data["agents"]) % len(DEFAULT_COLORS)]
            agent = {
                "agent_id": agent_id,
                "display_name": (str(display_name or agent_id)
                                 .strip()[:40] or agent_id),
                "tier": normalize_tier(tier),
                "color": color,
                "enabled": True,
                "created_at": _now(),
                "capabilities": normalize_capabilities(
                    tier, capabilities),
                "expires_at": _parse_expiry(expires_at),
                "allowed_ips": _parse_ips(allowed_ips),
            }
            self._data["agents"][agent_id] = agent
            self._audit_locked("agent_created", agent_id,
                               f"tier={agent['tier']}")
            self._save_locked()
            return self._public_agent(agent)

    def get_agent(self, agent_id: str) -> dict | None:
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            return self._public_agent(agent) if agent else None

    def list_agents(self) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            return [self._public_agent(a) for a in sorted(
                self._data["agents"].values(),
                key=lambda a: a.get("created_at") or 0)]

    def update_agent(self, agent_id: str, *,
                     display_name: str | None = None,
                     tier: str | None = None,
                     capabilities: dict | None = None,
                     expires_at=..., allowed_ips=...,
                     color: str | None = None) -> dict | None:
        """Identity-card save (owner panel only; no HTTP route).
        ``...`` = leave unchanged; expires_at/allowed_ips accept
        None/''/[] to clear. Changing tier without explicit
        capabilities resets checkboxes to that tier's defaults."""
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            if agent is None:
                return None
            if display_name is not None:
                name = str(display_name).strip()[:40]
                if not name:
                    raise ValueError("display_name cannot be empty")
                agent["display_name"] = name
            if tier is not None:
                agent["tier"] = normalize_tier(tier)
                if capabilities is None:
                    agent["capabilities"] = default_capabilities(
                        agent["tier"])
            if capabilities is not None:
                agent["capabilities"] = normalize_capabilities(
                    agent.get("tier"), capabilities)
            if expires_at is not ...:
                agent["expires_at"] = _parse_expiry(expires_at)
            if allowed_ips is not ...:
                agent["allowed_ips"] = _parse_ips(allowed_ips)
            if color:
                agent["color"] = str(color)[:16]
            self._audit_locked("agent_updated", agent_id,
                               f"tier={agent.get('tier')}")
            self._save_locked()
            return self._public_agent(agent)

    def delete_agent(self, agent_id: str) -> bool:
        """Remove the registry row entirely (owner panel only;
        for throwaway/test agents). Revoke is the normal path —
        delete also drops the audit-visible row, so the panel
        confirms first."""
        with self._lock:
            self._ensure_loaded()
            if agent_id not in self._data["agents"]:
                return False
            del self._data["agents"][agent_id]
            self._drop_bindings_locked(agent_id)
            self._audit_locked("agent_deleted", agent_id)
            self._save_locked()
            return True

    def _drop_bindings_locked(self, agent_id: str) -> list[str]:
        """Remove every device binding of an agent (revoke/delete);
        returns the dropped source IPs for the audit detail."""
        bindings = self._data.setdefault("device_bindings", {})
        dropped = [ip for ip, row in bindings.items()
                   if row.get("agent_id") == agent_id]
        for ip in dropped:
            del bindings[ip]
        return dropped

    def display_name(self, agent_id: str | None) -> str:
        if agent_id == OWNER_ID:
            return "主人"
        if agent_id == "all":
            return "全部 Agent"
        if not agent_id or agent_id in (HISTORY_ID,
                                        "token-holder"):
            return HISTORY_DISPLAY
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            return agent["display_name"] if agent else agent_id

    def revoke_agent(self, agent_id: str) -> bool:
        """Disable the agent and drop its device bindings at
        once. Re-approval in the panel (bind_device) is the only
        way back, and it re-enables explicitly."""
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            if agent is None:
                return False
            agent["enabled"] = False
            dropped = self._drop_bindings_locked(agent_id)
            self._audit_locked(
                "agent_revoked", agent_id,
                "bindings_dropped=" + ",".join(dropped)
                if dropped else "")
            self._save_locked()
            return True

    # ---------------------------------------------- device binding
    def device_binding(self, client_ip: str | None) -> dict | None:
        """Binding row for a source IP, or None. Read-only; the
        service calls this per request (mtime reload keeps panel
        approvals/revocations effective without a restart)."""
        if not client_ip:
            return None
        with self._lock:
            self._ensure_loaded()
            row = self._data.get("device_bindings", {}).get(
                str(client_ip))
            return dict(row) if row else None

    def list_device_bindings(self) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            return [{"ip": ip, **self._public_binding(row)}
                    for ip, row in sorted(
                        self._data.get("device_bindings",
                                       {}).items())]

    @staticmethod
    def _public_binding(row: dict) -> dict:
        return {"agent_id": row.get("agent_id"),
                "device_name": row.get("device_name") or "",
                "bound_at": _iso(row.get("bound_at"))}

    def bind_device(self, client_ip: str, agent_id: str,
                    device_name: str = "") -> dict:
        """Owner-panel approval: bind an overlay source IP to an
        agent. The agent's identity card (capabilities/expiry)
        governs device-authenticated requests. Re-binding an IP moves it to the new agent."""
        ip = str(client_ip or "").strip()
        if not is_overlay_ip(ip):
            raise ValueError(
                "只能绑定内网设备地址（Tailscale/局域网），"
                "公网地址不能绑定")
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            if agent is None:
                raise KeyError(agent_id)
            row = {"agent_id": agent_id,
                   "device_name": sanitize_device_name(device_name),
                   "bound_at": _now()}
            self._data.setdefault("device_bindings", {})[ip] = row
            self._data.setdefault("device_rejected", {}).pop(ip, None)
            agent["enabled"] = True
            self._audit_locked("device_bound", agent_id,
                               f"ip={ip} name={row['device_name']}")
            self._save_locked()
            return {"ip": ip, **self._public_binding(row)}

    def update_device_name(self, client_ip: str,
                           device_name: str) -> dict | None:
        """Bound device re-registering under a new name (owner
        renamed it in Tailscale): refresh the stored display name.
        Identity/binding unchanged; empty name keeps the old one."""
        name = sanitize_device_name(device_name)
        if not name:
            return self.device_binding(client_ip)
        with self._lock:
            self._ensure_loaded()
            row = self._data.get("device_bindings", {}).get(
                str(client_ip))
            if row is None:
                return None
            if row.get("device_name") != name:
                row["device_name"] = name
                self._audit_locked(
                    "device_renamed",
                    str(row.get("agent_id") or ""),
                    f"ip={client_ip} name={name}")
                self._save_locked()
            return {"ip": str(client_ip),
                    **self._public_binding(row)}

    def unbind_device(self, client_ip: str) -> bool:
        """Owner-panel revocation of one device binding; the
        device has no access until re-approved."""
        ip = str(client_ip or "").strip()
        with self._lock:
            self._ensure_loaded()
            row = self._data.setdefault(
                "device_bindings", {}).pop(ip, None)
            if row is None:
                return False
            self._audit_locked("device_unbound",
                               str(row.get("agent_id") or ""),
                               f"ip={ip}")
            self._save_locked()
            return True

    def device_rejection(self, client_ip: str | None) -> dict | None:
        if not client_ip:
            return None
        with self._lock:
            self._ensure_loaded()
            row = self._data.get("device_rejected", {}).get(
                str(client_ip))
            if not row:
                return None
            return {"ip": str(client_ip),
                    "device_name": row.get("device_name") or "",
                    "rejected_at": _iso(row.get("rejected_at")),
                    "rejected_ts": row.get("rejected_at")}

    def list_device_rejected(self) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            return [self.device_rejection(ip) for ip in sorted(
                self._data.get("device_rejected", {}))]

    def reject_device(self, client_ip: str,
                      device_name: str = "") -> dict:
        """Owner-panel rejection: the device cannot re-register
        during the cooldown (see device.py); the panel can clear
        the rejection to let it ask again."""
        ip = str(client_ip or "").strip()
        if not is_overlay_ip(ip):
            raise ValueError("只能拒绝内网设备地址")
        with self._lock:
            self._ensure_loaded()
            row = {"device_name": sanitize_device_name(device_name),
                   "rejected_at": _now()}
            self._data.setdefault("device_rejected", {})[ip] = row
            self._audit_locked("device_rejected", "",
                               f"ip={ip} name={row['device_name']}")
            self._save_locked()
            return {"ip": ip, "device_name": row["device_name"],
                    "rejected_at": _iso(row["rejected_at"])}

    def clear_device_rejection(self, client_ip: str) -> bool:
        ip = str(client_ip or "").strip()
        with self._lock:
            self._ensure_loaded()
            if self._data.setdefault(
                    "device_rejected", {}).pop(ip, None) is None:
                return False
            self._audit_locked("device_rejection_cleared", "",
                               f"ip={ip}")
            self._save_locked()
            return True

    def authenticate_device(self, client_ip: str | None,
                            now: float | None = None
                            ) -> Identity | None:
        """Resolve a bound overlay source IP to its agent
        identity. Gates: agent enabled, identity-card expiry,
        card IP binding. Public sources never match, even
        if a binding row somehow exists for one."""
        if not client_ip or not is_overlay_ip(client_ip):
            return None
        now = _now() if now is None else now
        with self._lock:
            self._ensure_loaded()
            row = self._data.get("device_bindings", {}).get(
                str(client_ip))
            if not row:
                return None
            agent = self._data["agents"].get(
                str(row.get("agent_id") or ""))
            if agent is None or not agent.get("enabled", True):
                return None
            expiry = agent.get("expires_at")
            if expiry and now >= float(expiry):
                return None
            bound_ips = agent.get("allowed_ips")
            if bound_ips and str(client_ip) not in bound_ips:
                return None
            tier = normalize_tier(agent.get("tier"))
            return Identity(
                agent["agent_id"],
                agent.get("display_name") or agent["agent_id"],
                tier, auth_method="device",
                color=agent.get("color") or "#64748b",
                capabilities=normalize_capabilities(
                    tier, agent.get("capabilities")),
                expires_at=expiry,
                allowed_ips=tuple(bound_ips or ()))

    def audit(self, limit: int = 100) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            return list(reversed(self._data["audit"][-limit:]))

    # ---------------------------------------------------------- public
    def _public_agent(self, agent: dict) -> dict:
        return {
            "agent_id": agent["agent_id"],
            "display_name": agent.get("display_name")
            or agent["agent_id"],
            "tier": normalize_tier(agent.get("tier")),
            "color": agent.get("color") or "#64748b",
            "enabled": bool(agent.get("enabled", True)),
            "created_at": _iso(agent.get("created_at")),
            "capabilities": normalize_capabilities(
                agent.get("tier"), agent.get("capabilities")),
            "capability_labels": CAPABILITY_LABELS,
            "expires_at": _iso(agent.get("expires_at")),
            "allowed_ips": list(agent.get("allowed_ips") or []),
            "device_bindings": [
                {"ip": ip, **self._public_binding(row)}
                for ip, row in sorted(
                    self._data.get("device_bindings", {}).items())
                if row.get("agent_id") == agent["agent_id"]],
        }


class PresenceStore:
    """Service-observed facts: last seen, lease, counters, audit.

    Written only by the service process; the panel reads it."""

    def __init__(self, data_dir=None):
        self._dir = data_dir
        self._lock = threading.RLock()
        self._data: dict = {"agents": {}, "lease": None, "audit": []}
        self._loaded = False
        self._mtime = None
        self._last_persist = 0.0

    @property
    def _path(self):
        base = self._dir if self._dir is not None else settings.data_dir
        return base / "presence.json"

    def _ensure_loaded(self, *, for_write: bool = False) -> None:
        # The service is the only writer: once loaded, its in-memory
        # copy is authoritative. Readers (panel) reload on mtime.
        if self._loaded and for_write:
            return
        try:
            mtime = self._path.stat().st_mtime
        except Exception:
            mtime = None
        if self._loaded and mtime == self._mtime:
            return
        self._loaded = True
        self._mtime = mtime
        data = {"agents": {}, "lease": None, "audit": []}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        if isinstance(raw, dict):
            if isinstance(raw.get("agents"), dict):
                data["agents"] = raw["agents"]
            if isinstance(raw.get("lease"), dict):
                data["lease"] = raw["lease"]
            if isinstance(raw.get("audit"), list):
                data["audit"] = raw["audit"]
        self._data = data

    def _save_locked(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._data, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(self._path)
            self._last_persist = time.monotonic()
            try:
                self._mtime = self._path.stat().st_mtime
            except Exception:
                pass
        except Exception:
            logger.exception("presence: failed to persist")

    def _row_locked(self, agent_id: str) -> dict:
        return self._data["agents"].setdefault(agent_id, {
            "last_seen_at": None, "counters": {}})

    def touch(self, identity: Identity) -> None:
        """Record a real authenticated request. Persist throttled;
        in-memory value is exact, panel may lag a few seconds."""
        now = _now()
        with self._lock:
            self._ensure_loaded(for_write=True)
            row = self._row_locked(identity.agent_id)
            row["last_seen_at"] = now
            if time.monotonic() - self._last_persist > 10:
                self._save_locked()

    def counter(self, agent_id: str, name: str,
                amount: float = 1) -> None:
        with self._lock:
            self._ensure_loaded(for_write=True)
            row = self._row_locked(agent_id)
            counters = row.setdefault("counters", {})
            counters[name] = round(
                float(counters.get(name) or 0) + amount, 1)
            self._save_locked()

    def audit(self, event: str, agent_id: str = "",
              detail: str = "") -> None:
        with self._lock:
            self._ensure_loaded(for_write=True)
            self._data["audit"].append({
                "at": _now(), "event": event,
                "agent_id": agent_id, "actor": agent_id or "service",
                "detail": detail[:200]})
            del self._data["audit"][:-MAX_AUDIT]
            self._save_locked()

    def set_lease(self, lease: dict | None) -> None:
        with self._lock:
            self._ensure_loaded(for_write=True)
            self._data["lease"] = lease
            self._save_locked()

    def snapshot(self) -> dict:
        with self._lock:
            self._ensure_loaded()
            return json.loads(json.dumps(self._data))

    def agent_presence(self, agent_id: str) -> dict:
        with self._lock:
            self._ensure_loaded()
            row = self._data["agents"].get(agent_id) or {}
            last = row.get("last_seen_at")
            return {
                "last_seen_at": _iso(last),
                "last_seen_age_seconds": (
                    round(max(0.0, _now() - last), 1) if last
                    else None),
                "counters": dict(row.get("counters") or {}),
            }


class GuiLease:
    """Single GUI holder arbitration.

    Acquired implicitly on an agent's first GUI write, held across
    operations until explicit release, 5 minutes without GUI
    activity, owner takeover, or owner force-release. Bound to
    actor+instance (0.10.38), NOT to a Task: task_id is an optional
    association for display, finishing a task releases nothing,
    and an explicit Task grants no renewal privilege. Another
    agent — or another instance of the same agent — gets an
    immediate 409 with holder facts. Clients without an
    instance_id refresh the same agent's lease (compat)."""

    def __init__(self, idle_seconds: float = LEASE_IDLE_SECONDS,
                 clock=time.time, on_change=None, on_stats=None,
                 on_epoch_bump=None):
        self.idle_seconds = idle_seconds
        self._clock = clock
        self._lock = threading.RLock()
        self._holder: dict | None = None
        # Fencing epoch (0.10.37): increments on every holder
        # change (acquire by a new holder, any release). A GUI
        # write that queued under an older epoch is rejected
        # server-side even if it was granted when it arrived —
        # the old holder cannot write after losing the lease.
        self._epoch = 0
        self._on_change = on_change      # fn(public|None)
        self._on_stats = on_stats        # fn(agent_id, name, amount)
        # fn() — wired to the takeover/control epoch so a lease
        # release also stales expected_epoch coordinates.
        self._on_epoch_bump = on_epoch_bump
        self._control_mtime = None
        self._control_seen_at = 0.0

    def _public_locked(self, now: float) -> dict | None:
        if not self._holder:
            return None
        h = self._holder
        return {
            "holder_agent_id": h["agent_id"],
            "holder_display_name": h["display_name"],
            "holder_task_id": h.get("task_id"),
            "holder_task_title": h.get("task_title", ""),
            "holder_instance_id": h.get("instance_id", ""),
            "last_activity_at": _iso(h["last_activity_at"]),
            "acquired_at": _iso(h["acquired_at"]),
            "held_seconds": round(now - h["acquired_at"], 1),
            "idle_seconds": round(now - h["last_activity_at"], 1),
            "idle_release_seconds": self.idle_seconds,
            "lease_epoch": h.get("epoch", self._epoch),
        }

    def _release_locked(self, reason: str, now: float) -> dict | None:
        holder = self._holder
        if not holder:
            return None
        self._holder = None
        self._epoch += 1
        if self._on_epoch_bump:
            try:
                self._on_epoch_bump()
            except Exception:
                pass
        if self._on_stats:
            self._on_stats(holder["agent_id"], "gui_lease_seconds",
                           max(0.0, now - holder["acquired_at"]))
        if self._on_change:
            self._on_change(None)
        logger.info("gui lease released agent=%s reason=%s",
                    holder["agent_id"], reason)
        return holder

    def _expire_locked(self, now: float) -> None:
        if self._holder and now - self._holder["last_activity_at"] \
                > self.idle_seconds:
            self._release_locked("idle_timeout", now)

    def check_control_file(self, data_dir=None) -> None:
        """Owner force-release from the panel (other process):
        lease-control.json {at, agent_id|null}."""
        base = data_dir if data_dir is not None else settings.data_dir
        path = base / "lease-control.json"
        try:
            mtime = path.stat().st_mtime
        except Exception:
            return
        with self._lock:
            if mtime == self._control_mtime:
                return
            self._control_mtime = mtime
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return
            at = float(raw.get("at") or 0)
            if at <= self._control_seen_at:
                return
            self._control_seen_at = at
            target = raw.get("agent_id")
            if self._holder and (not target
                                  or target == self._holder["agent_id"]):
                self._release_locked("owner_force_release",
                                     self._clock())

    def acquire(self, identity: Identity, task_id: str | None = None,
                task_title: str = "",
                instance_id: str = "") -> tuple[bool, dict | None]:
        """(granted, holder_public). On conflict holder_public is
        the OTHER agent's lease facts for the 409 body."""
        self.check_control_file()
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            if self._holder is None:
                self._epoch += 1
                self._holder = {
                    "epoch": self._epoch,
                    "agent_id": identity.agent_id,
                    "display_name": identity.display_name,
                    "task_id": task_id,
                    "task_title": task_title or "",
                    "instance_id": instance_id or "",
                    "acquired_at": now,
                    "last_activity_at": now,
                }
                if self._on_stats:
                    self._on_stats(identity.agent_id,
                                   "gui_lease_acquisitions", 1)
                if self._on_change:
                    self._on_change(self._public_locked(now))
                logger.info("gui lease acquired agent=%s task=%s",
                            identity.agent_id, task_id)
                return True, self._public_locked(now)
            if self._holder["agent_id"] == identity.agent_id and (
                    not instance_id
                    or not self._holder.get("instance_id")
                    or self._holder.get("instance_id")
                    == instance_id):
                self._holder["last_activity_at"] = now
                if instance_id:
                    self._holder["instance_id"] = instance_id
                if task_id:
                    self._holder["task_id"] = task_id
                    if task_title:
                        self._holder["task_title"] = task_title
                return True, self._public_locked(now)
            if self._on_stats:
                self._on_stats(identity.agent_id,
                               "gui_busy_conflicts", 1)
            return False, self._public_locked(now)

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    def validate(self, agent_id: str | None,
                 epoch: int | None,
                 instance_id: str = "") -> bool:
        """Fencing check: still the holder, same epoch, not idle-
        expired. Renewal is NOT done here — only real GUI writes
        (acquire in gui_serial / touch after one) renew; reads,
        snapshots and heartbeats never extend the lease."""
        if not agent_id or epoch is None:
            return False
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            return bool(self._holder
                        and self._holder["agent_id"] == agent_id
                        and self._holder.get("epoch") == epoch
                        and (not instance_id
                             or not self._holder.get("instance_id")
                             or self._holder.get("instance_id")
                             == instance_id))

    def touch_activity(self, agent_id: str,
                       epoch: int | None = None,
                       instance_id: str = "") -> None:
        with self._lock:
            if self._holder and self._holder["agent_id"] == agent_id \
                    and (epoch is None
                         or self._holder.get("epoch") == epoch) \
                    and (not instance_id
                         or not self._holder.get("instance_id")
                         or self._holder.get("instance_id")
                         == instance_id):
                self._holder["last_activity_at"] = self._clock()

    def release(self, agent_id: str | None = None,
                reason: str = "released",
                task_id: str | None = None) -> bool:
        """Release own lease (agent_id given), lease of a finished
        task (task_id), or any lease (owner takeover: both None)."""
        now = self._clock()
        with self._lock:
            if not self._holder:
                return False
            if agent_id and self._holder["agent_id"] != agent_id:
                return False
            if task_id and self._holder.get("task_id") != task_id:
                return False
            self._release_locked(reason, now)
            return True

    def current(self) -> dict | None:
        self.check_control_file()
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            return self._public_locked(now)

    def reset(self) -> None:
        with self._lock:
            self._holder = None
            self._epoch = 0


agent_store = AgentStore()
presence_store = PresenceStore()


def _wire_lease() -> GuiLease:
    return GuiLease(
        on_change=lambda public: presence_store.set_lease(public),
        on_stats=lambda agent_id, name, amount:
            presence_store.counter(agent_id, name, amount))


gui_lease = _wire_lease()


def agent_summaries(store: AgentStore | None = None,
                    presence: PresenceStore | None = None,
                    tasks: list[dict] | None = None,
                    lease: dict | None = None) -> dict:
    """Panel/API view: registry + presence facts + current
    task + lease. No secrets, no fake online flag."""
    store = store or agent_store
    presence = presence or presence_store
    if lease is None:
        lease = gui_lease.current()
    open_by_agent: dict[str, dict] = {}
    for task in tasks or []:
        if task.get("status") in ("completed", "cancelled", "failed"):
            continue
        owner = task.get("owner_agent_id") or task.get("auth_principal")
        if owner and owner not in open_by_agent:
            open_by_agent[owner] = {
                "task_id": task.get("id"), "title": task.get("title"),
                "status": task.get("status")}
    agents = []
    for agent in store.list_agents():
        row = dict(agent)
        row.update(presence.agent_presence(agent["agent_id"]))
        row["current_task"] = open_by_agent.get(agent["agent_id"])
        row["holds_gui_lease"] = bool(
            lease and lease["holder_agent_id"] == agent["agent_id"])
        agents.append(row)
    return {"agents": agents, "gui_lease": lease}

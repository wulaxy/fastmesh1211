"""Multi-agent identity registry, presence facts and GUI lease.

0.10.35 adds the identity card: editable display name, per-agent
capability checkboxes (authoritative, enforced before execution),
optional expiry and IP binding. Identity-card editing itself is
owner-panel only — no HTTP route grants it, whatever the
``agent_admin`` capability says (that capability only covers
non-identity admin such as toggling listener adapters).

Identity comes from the credential, never from self-report: each
agent has its own token(s), auth compares SHA-256 hashes
(``agents.json`` in the data dir; since 0.10.41 a DPAPI-sealed
recoverable copy sits beside each hash for owner-panel copy only,
see token_vault), and ``auth_principal`` everywhere
(task ownership, timeline, stats, bubble) is the agent the token
belongs to. The pre-multi-agent shared token keeps working during
the transition as the explicit ``legacy`` identity until the owner
revokes it in the panel; its hash can be migrated into the registry
so no plaintext token remains in config.

Presence is facts only — last request time, current task, GUI lease
holder. No heartbeat, no fake "online": these agents are not
resident processes, so the server only reports what it observed.
Presence/lease/counters live in ``presence.json`` written by the
service process; the registry is written by the panel (create /
rotate / revoke) and read by the service with mtime reload, so a
revocation takes effect without a restart and the two processes
never write the same file.

Device binding (0.10.46): an overlay device (Tailscale node) can be
bound to an agent by the owner in the panel; requests from that
source IP then authenticate as the agent without a token — the
overlay already authenticated the device, and the token never has
to travel through chat. Unknown devices can only file a pending
registration request (``device_pending.json``, service-written);
nothing is auto-bound, approval/rejection/unbinding are panel-only
writes to the registry, and token auth keeps working unchanged.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from . import token_vault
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
LEGACY_ID = "legacy"
LEGACY_DISPLAY = "旧 Token（身份未验证）"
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


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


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
    token_id: str | None = None
    legacy: bool = False
    color: str = "#64748b"
    capabilities: dict | None = None
    expires_at: float | None = None
    allowed_ips: tuple = ()
    # How this request proved itself: "token" (per-agent token),
    # "device" (owner-bound overlay source IP, no token), or
    # "legacy" (shared transition token). Audit/display only —
    # capabilities and L3 rules are identical either way.
    auth_method: str = "token"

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
                "tier": self.tier, "legacy": self.legacy,
                "auth_method": self.auth_method,
                "color": self.color,
                "capabilities": normalize_capabilities(
                    self.tier, self.capabilities),
                "expires_at": _iso(self.expires_at),
                "allowed_ips": list(self.allowed_ips)}


LEGACY_IDENTITY = Identity(
    LEGACY_ID, LEGACY_DISPLAY, "operate", legacy=True,
    color="#b45309", auth_method="legacy",
    capabilities=default_capabilities("operate"))


class AgentStore:
    """Registry of agents + token hashes + legacy state + audit.

    Written by the panel / deployment seeding; the service only
    reads (mtime reload), so revoke/rotate apply immediately."""

    def __init__(self, data_dir=None):
        self._dir = data_dir
        self._lock = threading.RLock()
        self._data: dict = {"agents": {}, "legacy": {}, "audit": [],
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
        data = {"agents": {}, "legacy": {}, "audit": [],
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
            if isinstance(raw.get("legacy"), dict):
                data["legacy"] = raw["legacy"]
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
                LEGACY_ID, OWNER_ID, "all"):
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
                "tokens": [],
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
        if not agent_id or agent_id in (LEGACY_ID, "token-holder"):
            return LEGACY_DISPLAY
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            return agent["display_name"] if agent else agent_id

    def issue_token(self, agent_id: str, *,
                    expires_at=None,
                    allowed_ips=None) -> tuple[dict, str]:
        """Create a token; plaintext returned ONCE to the caller
        (panel shows it once / deployment writes it to its owner).
        Auth storage is the SHA-256 hash; since 0.10.41 a DPAPI-
        sealed copy is kept beside it so the owner panel can copy
        the current token later (token_vault; panel-only, no HTTP
        route returns it). Issuing re-enables a revoked agent.
        Older active tokens stay valid — reset is rotate_token."""
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            if agent is None:
                raise KeyError(agent_id)
            plaintext = f"fm_{agent_id}_{secrets.token_urlsafe(32)}"
            meta = {
                "token_id": uuid.uuid4().hex[:16],
                "prefix": plaintext[:len(agent_id) + 11] + "…",
                "hash": token_hash(plaintext),
                # DPAPI-sealed recoverable copy for panel copy;
                # None off-Windows / pre-0.10.41 rows (copy then
                # needs one reset first). Never in public views.
                "vault": token_vault.seal(plaintext),
                "created_at": _now(),
                "revoked_at": None,
                # Optional per-token expiry / IP binding; the
                # agent-level card values apply on top (both
                # enforced when set).
                "expires_at": _parse_expiry(expires_at),
                "allowed_ips": _parse_ips(allowed_ips),
            }
            agent.setdefault("tokens", []).append(meta)
            agent["enabled"] = True
            self._audit_locked("token_issued", agent_id,
                               meta["token_id"])
            self._save_locked()
            return self._public_token(meta), plaintext

    def rotate_token(self, agent_id: str) -> tuple[dict, str]:
        """Reset (重置 Token): every previous token of this agent
        dies immediately, then a fresh one is issued. This is the
        panel reset path — distinct from copying the current one."""
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            if agent is None:
                raise KeyError(agent_id)
            now = _now()
            for meta in agent.get("tokens", []):
                if not meta.get("revoked_at"):
                    meta["revoked_at"] = now
                meta.pop("vault", None)
            self._audit_locked("token_reset", agent_id)
            self._save_locked()
        return self.issue_token(agent_id)

    def reveal_token(self, agent_id: str) -> str | None:
        """Panel-only: current token plaintext for clipboard copy.
        None when the active token predates sealed storage (owner
        must reset once) or DPAPI cannot unseal it. Callers must
        never log/return this over HTTP."""
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            if not agent or not agent.get("enabled", True):
                return None
            for meta in reversed(agent.get("tokens", [])):
                if meta.get("revoked_at"):
                    continue
                plain = token_vault.unseal(meta.get("vault"))
                if plain and secrets.compare_digest(
                        token_hash(plain), str(meta.get("hash") or "")):
                    return plain
                return None
            return None

    def revoke_token(self, agent_id: str, token_id: str) -> bool:
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            if agent is None:
                return False
            for meta in agent.get("tokens", []):
                if meta.get("token_id") == token_id \
                        and not meta.get("revoked_at"):
                    meta["revoked_at"] = _now()
                    meta.pop("vault", None)
                    self._audit_locked("token_revoked", agent_id,
                                       token_id)
                    self._save_locked()
                    return True
            return False

    def revoke_agent(self, agent_id: str) -> bool:
        """Disable the agent, revoke all its tokens and drop its
        device bindings at once (re-issuing a token later does not
        silently revive a binding the owner revoked)."""
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            if agent is None:
                return False
            now = _now()
            agent["enabled"] = False
            for meta in agent.get("tokens", []):
                if not meta.get("revoked_at"):
                    meta["revoked_at"] = now
                meta.pop("vault", None)
            dropped = self._drop_bindings_locked(agent_id)
            self._audit_locked(
                "agent_revoked", agent_id,
                "bindings_dropped=" + ",".join(dropped)
                if dropped else "")
            self._save_locked()
            return True

    # ---------------------------------------------------------- legacy
    def legacy_status(self) -> dict:
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.get("legacy") or {}
            return {"revoked": bool(legacy.get("revoked")),
                    "hashed": bool(legacy.get("hash")),
                    "copyable": bool(legacy.get("vault"))
                    and not legacy.get("revoked"),
                    "revoked_at": _iso(legacy.get("revoked_at"))}

    def set_legacy_hash(self, plaintext_token: str) -> None:
        """Migrate the shared token to hash-only storage so the
        plaintext can be removed from config/token file."""
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.setdefault("legacy", {})
            legacy["hash"] = token_hash(plaintext_token)
            legacy.pop("vault", None)
            legacy.setdefault("revoked", False)
            self._audit_locked("legacy_hashed", LEGACY_ID)
            self._save_locked()

    def seal_legacy(self, plaintext_token: str) -> bool:
        """Migrate a plaintext legacy token to hash + DPAPI-sealed
        storage so the panel can copy it without plaintext at
        rest. False when sealing is unavailable (keep plaintext
        path; copy still works from config)."""
        sealed = token_vault.seal(plaintext_token)
        if not sealed:
            return False
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.setdefault("legacy", {})
            legacy["hash"] = token_hash(plaintext_token)
            legacy["vault"] = sealed
            legacy.setdefault("revoked", False)
            self._audit_locked("legacy_sealed", LEGACY_ID)
            self._save_locked()
            return True

    def reset_legacy_token(self) -> str:
        """Reset the shared legacy token: old one dies now, fresh
        plaintext returned once to the panel, hash + sealed copy
        stored. Un-revokes (owner explicitly re-issuing)."""
        plaintext = f"fm_legacy_{secrets.token_urlsafe(32)}"
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.setdefault("legacy", {})
            legacy["hash"] = token_hash(plaintext)
            legacy["vault"] = token_vault.seal(plaintext)
            legacy["revoked"] = False
            legacy.pop("revoked_at", None)
            self._audit_locked("legacy_reset", LEGACY_ID)
            self._save_locked()
            return plaintext

    def reveal_legacy_token(self) -> str | None:
        """Panel-only legacy copy source (sealed copy)."""
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.get("legacy") or {}
            if legacy.get("revoked"):
                return None
            plain = token_vault.unseal(legacy.get("vault"))
            if plain and secrets.compare_digest(
                    token_hash(plain), str(legacy.get("hash") or "")):
                return plain
            return None

    def revoke_legacy(self) -> None:
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.setdefault("legacy", {})
            legacy["revoked"] = True
            legacy["revoked_at"] = _now()
            legacy.pop("hash", None)
            legacy.pop("vault", None)
            self._audit_locked("legacy_revoked", LEGACY_ID)
            self._save_locked()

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
        governs device-authenticated requests exactly like token
        ones. Re-binding an IP moves it to the new agent."""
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

    def unbind_device(self, client_ip: str) -> bool:
        """Owner-panel revocation of one device binding; the
        device falls back to token auth / pending registration."""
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
        """Resolve a bound overlay source IP to its agent identity
        (no token). Same gates as token auth: agent enabled, card
        expiry, card IP binding. Public sources never match, even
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
                tier, token_id=None, auth_method="device",
                color=agent.get("color") or "#64748b",
                capabilities=normalize_capabilities(
                    tier, agent.get("capabilities")),
                expires_at=expiry,
                allowed_ips=tuple(bound_ips or ()))

    # ---------------------------------------------------------- auth
    def authenticate(self, supplied: str | None,
                     legacy_plaintext: str = "",
                     client_ip: str | None = None,
                     now: float | None = None) -> Identity | None:
        """Resolve token -> identity. Expiry (agent card or token)
        and IP binding (either level, when set) are enforced here;
        failures look like a bad token (401, no detail leak).
        client_ip None = caller could not determine it (internal
        lookups); HTTP paths always pass it."""
        if not supplied:
            return None
        digest = token_hash(supplied)
        now = _now() if now is None else now
        with self._lock:
            self._ensure_loaded()
            for agent in self._data["agents"].values():
                if not agent.get("enabled", True):
                    continue
                for meta in agent.get("tokens", []):
                    if meta.get("revoked_at"):
                        continue
                    if secrets.compare_digest(
                            digest, str(meta.get("hash") or "")):
                        for expiry in (agent.get("expires_at"),
                                       meta.get("expires_at")):
                            if expiry and now >= float(expiry):
                                return None
                        for bound in (agent.get("allowed_ips"),
                                      meta.get("allowed_ips")):
                            if bound and client_ip is not None \
                                    and client_ip not in bound:
                                return None
                        tier = normalize_tier(agent.get("tier"))
                        return Identity(
                            agent["agent_id"],
                            agent.get("display_name")
                            or agent["agent_id"],
                            tier,
                            token_id=meta.get("token_id"),
                            color=agent.get("color") or "#64748b",
                            capabilities=normalize_capabilities(
                                tier, agent.get("capabilities")),
                            expires_at=agent.get("expires_at")
                            or meta.get("expires_at"),
                            allowed_ips=tuple(
                                agent.get("allowed_ips") or ()))
            legacy = self._data.get("legacy") or {}
            if not legacy.get("revoked"):
                stored_hash = str(legacy.get("hash") or "")
                if stored_hash and secrets.compare_digest(
                        digest, stored_hash):
                    return LEGACY_IDENTITY
                if legacy_plaintext and secrets.compare_digest(
                        supplied, legacy_plaintext):
                    return LEGACY_IDENTITY
            return None

    def audit(self, limit: int = 100) -> list[dict]:
        with self._lock:
            self._ensure_loaded()
            return list(reversed(self._data["audit"][-limit:]))

    # ---------------------------------------------------------- public
    @staticmethod
    def _public_token(meta: dict) -> dict:
        return {"token_id": meta.get("token_id"),
                "prefix": meta.get("prefix", ""),
                "created_at": _iso(meta.get("created_at")),
                "revoked_at": _iso(meta.get("revoked_at")),
                "expires_at": _iso(meta.get("expires_at")),
                "allowed_ips": list(meta.get("allowed_ips") or []),
                # Panel copy availability only; the sealed blob
                # itself never leaves the registry file.
                "copyable": bool(meta.get("vault"))
                and not meta.get("revoked_at"),
                "active": not meta.get("revoked_at")}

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
            "tokens": [self._public_token(m)
                       for m in agent.get("tokens", [])],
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
            "last_seen_at": None, "last_token_id": None,
            "token_last_used": {}, "counters": {}})

    def touch(self, identity: Identity) -> None:
        """Record a real authenticated request. Persist throttled;
        in-memory value is exact, panel may lag a few seconds."""
        now = _now()
        with self._lock:
            self._ensure_loaded(for_write=True)
            row = self._row_locked(identity.agent_id)
            row["last_seen_at"] = now
            if identity.token_id:
                row["last_token_id"] = identity.token_id
                row.setdefault("token_last_used", {})[
                    identity.token_id] = now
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
                "token_last_used": {
                    k: _iso(v) for k, v in
                    (row.get("token_last_used") or {}).items()},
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
    immediate 409 with holder facts. Legacy clients without an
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
    """Panel/API view: registry + presence facts + current task +
    lease + legacy state. No hashes, no plaintext, no online flag."""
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
        for tok in row["tokens"]:
            tok["last_used_at"] = row["token_last_used"].get(
                tok["token_id"])
        row["current_task"] = open_by_agent.get(agent["agent_id"])
        row["holds_gui_lease"] = bool(
            lease and lease["holder_agent_id"] == agent["agent_id"])
        agents.append(row)
    legacy_presence = presence.agent_presence(LEGACY_ID)
    return {
        "agents": agents,
        "legacy": {**store.legacy_status(), **legacy_presence,
                   "current_task": open_by_agent.get(LEGACY_ID),
                   "holds_gui_lease": bool(
                       lease and lease["holder_agent_id"] == LEGACY_ID)},
        "gui_lease": lease,
    }

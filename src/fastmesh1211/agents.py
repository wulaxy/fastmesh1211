"""Multi-agent identity registry, presence facts and GUI lease (0.10.34).

Identity comes from the credential, never from self-report: each
agent has its own token(s), the server stores only SHA-256 hashes
(``agents.json`` in the data dir), and ``auth_principal`` everywhere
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
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from .core import logger, settings

TIERS = ("operate", "readonly")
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


def normalize_tier(tier: str | None) -> str:
    value = str(tier or "operate").strip().lower()
    if value == "operator":  # design-doc spelling
        value = "operate"
    return value if value in TIERS else "readonly"


@dataclass(frozen=True)
class Identity:
    agent_id: str
    display_name: str
    tier: str = "operate"
    token_id: str | None = None
    legacy: bool = False
    color: str = "#64748b"

    @property
    def readonly(self) -> bool:
        return self.tier == "readonly"

    def public(self) -> dict:
        return {"agent_id": self.agent_id,
                "display_name": self.display_name,
                "tier": self.tier, "legacy": self.legacy,
                "color": self.color}


LEGACY_IDENTITY = Identity(LEGACY_ID, LEGACY_DISPLAY, "operate",
                           legacy=True, color="#b45309")


class AgentStore:
    """Registry of agents + token hashes + legacy state + audit.

    Written by the panel / deployment seeding; the service only
    reads (mtime reload), so revoke/rotate apply immediately."""

    def __init__(self, data_dir=None):
        self._dir = data_dir
        self._lock = threading.RLock()
        self._data: dict = {"agents": {}, "legacy": {}, "audit": []}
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
        data = {"agents": {}, "legacy": {}, "audit": []}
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
                     color: str = "") -> dict:
        agent_id = str(agent_id or "").strip().lower()
        if not _AGENT_ID_RE.match(agent_id) or agent_id == LEGACY_ID:
            raise ValueError("agent_id must be a lowercase slug "
                             "(a-z, 0-9, -, _), not 'legacy'")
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

    def display_name(self, agent_id: str | None) -> str:
        if not agent_id or agent_id in (LEGACY_ID, "token-holder"):
            return LEGACY_DISPLAY
        with self._lock:
            self._ensure_loaded()
            agent = self._data["agents"].get(agent_id)
            return agent["display_name"] if agent else agent_id

    def issue_token(self, agent_id: str) -> tuple[dict, str]:
        """Create a token; plaintext returned ONCE to the caller
        (panel shows it once / deployment writes it to its owner).
        Only the hash is stored. Issuing re-enables a revoked agent
        (owner action = rotate)."""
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
                "created_at": _now(),
                "revoked_at": None,
            }
            agent.setdefault("tokens", []).append(meta)
            agent["enabled"] = True
            self._audit_locked("token_issued", agent_id,
                               meta["token_id"])
            self._save_locked()
            return self._public_token(meta), plaintext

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
                    self._audit_locked("token_revoked", agent_id,
                                       token_id)
                    self._save_locked()
                    return True
            return False

    def revoke_agent(self, agent_id: str) -> bool:
        """Disable the agent and revoke all its tokens at once."""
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
            self._audit_locked("agent_revoked", agent_id)
            self._save_locked()
            return True

    # ---------------------------------------------------------- legacy
    def legacy_status(self) -> dict:
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.get("legacy") or {}
            return {"revoked": bool(legacy.get("revoked")),
                    "hashed": bool(legacy.get("hash")),
                    "revoked_at": _iso(legacy.get("revoked_at"))}

    def set_legacy_hash(self, plaintext_token: str) -> None:
        """Migrate the shared token to hash-only storage so the
        plaintext can be removed from config/token file."""
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.setdefault("legacy", {})
            legacy["hash"] = token_hash(plaintext_token)
            legacy.setdefault("revoked", False)
            self._audit_locked("legacy_hashed", LEGACY_ID)
            self._save_locked()

    def revoke_legacy(self) -> None:
        with self._lock:
            self._ensure_loaded()
            legacy = self._data.setdefault("legacy", {})
            legacy["revoked"] = True
            legacy["revoked_at"] = _now()
            legacy.pop("hash", None)
            self._audit_locked("legacy_revoked", LEGACY_ID)
            self._save_locked()

    # ---------------------------------------------------------- auth
    def authenticate(self, supplied: str | None,
                     legacy_plaintext: str = "") -> Identity | None:
        if not supplied:
            return None
        digest = token_hash(supplied)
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
                        return Identity(
                            agent["agent_id"],
                            agent.get("display_name")
                            or agent["agent_id"],
                            normalize_tier(agent.get("tier")),
                            token_id=meta.get("token_id"),
                            color=agent.get("color") or "#64748b")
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
            "tokens": [self._public_token(m)
                       for m in agent.get("tokens", [])],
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
    operations until explicit release, task completion, 5 minutes
    without GUI activity, owner takeover, or owner force-release
    from the panel. Another agent's GUI write gets an immediate
    409 with holder facts — never a silent queue across agents.
    The same agent re-entering (any of its tasks) just refreshes
    activity; the serial lock still prevents interleaving."""

    def __init__(self, idle_seconds: float = LEASE_IDLE_SECONDS,
                 clock=time.time, on_change=None, on_stats=None):
        self.idle_seconds = idle_seconds
        self._clock = clock
        self._lock = threading.RLock()
        self._holder: dict | None = None
        self._on_change = on_change      # fn(public|None)
        self._on_stats = on_stats        # fn(agent_id, name, amount)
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
            "acquired_at": _iso(h["acquired_at"]),
            "held_seconds": round(now - h["acquired_at"], 1),
            "idle_seconds": round(now - h["last_activity_at"], 1),
            "idle_release_seconds": self.idle_seconds,
        }

    def _release_locked(self, reason: str, now: float) -> dict | None:
        holder = self._holder
        if not holder:
            return None
        self._holder = None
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
                task_title: str = "") -> tuple[bool, dict | None]:
        """(granted, holder_public). On conflict holder_public is
        the OTHER agent's lease facts for the 409 body."""
        self.check_control_file()
        now = self._clock()
        with self._lock:
            self._expire_locked(now)
            if self._holder is None:
                self._holder = {
                    "agent_id": identity.agent_id,
                    "display_name": identity.display_name,
                    "task_id": task_id,
                    "task_title": task_title or "",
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
            if self._holder["agent_id"] == identity.agent_id:
                self._holder["last_activity_at"] = now
                if task_id:
                    self._holder["task_id"] = task_id
                    if task_title:
                        self._holder["task_title"] = task_title
                return True, self._public_locked(now)
            if self._on_stats:
                self._on_stats(identity.agent_id,
                               "gui_busy_conflicts", 1)
            return False, self._public_locked(now)

    def touch_activity(self, agent_id: str) -> None:
        with self._lock:
            if self._holder and self._holder["agent_id"] == agent_id:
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

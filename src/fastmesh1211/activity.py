"""Agent activity display state and user-takeover lock.

The service process owns this state.  It classifies every HTTP request
into the operation shown in the top bubble, tracks in-flight work (so
long exec/file transfers keep their label until the response body has
actually finished), and implements the user-grabs-control lock:

* physical mouse/keyboard input during an Agent GUI session flips the
  state to ``user_takeover``;
* GUI-mutating routes then fail with HTTP 423 / ``USER_TAKEOVER`` and
  an instruction the Agent can act on;
* clicking the bubble (or the tray fallback) resumes after a short
  grace period and wakes ``/gui/wait-resume`` long-pollers.

Everything except the ASGI middleware and the FastAPI gate dependency
is pure logic with an injectable clock, so it is unit-testable on any
platform.  The Win32 overlay/hooks live in overlay.py and only feed
events into / read display state out of this module.
"""
from __future__ import annotations

import itertools
import re
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from fastapi import HTTPException, Request

from .agents import gui_lease, presence_store

USER_TAKEOVER_INSTRUCTION = (
    "用户正在接管桌面。停止鼠标和键盘操作，不要重试，"
    "用 /gui/wait-resume 等待用户恢复。等了一阵还没恢复时，"
    "可以调用一次 POST /gui/request-resume 申请恢复"
    "（用户可能在远程桌面里看不见顶部气泡，申请会弹窗让他点允许/拒绝）；"
    "被拒绝或冷却中就继续等，不要反复申请。"
    "恢复后先截图确认界面状态，不要沿用旧坐标。"
)
RESUMED_INSTRUCTION = (
    "用户已让 Agent 继续。先截图确认界面状态，不要沿用旧坐标。"
)
DENIED_INSTRUCTION = (
    "用户暂不允许 Agent 继续。停止鼠标和键盘操作，"
    "冷却结束前不要再次申请恢复；继续用 /gui/wait-resume 等待。"
)
WAIT_ENDPOINT = "/gui/wait-resume"
REQUEST_RESUME_ENDPOINT = "/gui/request-resume"
STALE_EPOCH_INSTRUCTION = (
    "桌面控制权已经易手过（用户接管/恢复），你手里的坐标和焦点假设"
    "可能已经失效。先重新截图或 GET /snapshot 确认界面与目标，"
    "再用新的 epoch 操作，不要沿用旧坐标。"
)
# Resume-request anti-nag timings (seconds).
RESUME_REQUEST_TIMEOUT = 120.0   # dialog auto-close -> dismissed
RESUME_REQUEST_DENY_COOLDOWN = 300.0
RESUME_REQUEST_DISMISS_COOLDOWN = 60.0
RESUME_REQUEST_REASON_MAX = 80

# Display kinds.  ``agent_takeover`` is mouse/keyboard input (the only
# class that gets the flashing blue bubble halo); ``user_takeover`` is the
# lock state after the human grabs the mouse/keyboard.
IDLE = "idle"
VIEW = "view"
DESKTOP = "desktop"
FILE = "file"
EXEC = "exec"
SYSTEM = "system"
AGENT_TAKEOVER = "agent_takeover"
FAILED = "failed"
UNAUTHORIZED = "unauthorized"
USER_TAKEOVER = "user_takeover"
RESUMING = "resuming"

# Concurrent-operation display priority (higher wins):
# takeover > exec > file > desktop > view/system.
_PRIORITY = {
    VIEW: 10,
    SYSTEM: 10,
    DESKTOP: 20,
    FILE: 30,
    EXEC: 40,
    AGENT_TAKEOVER: 50,
}

_LABELS = {
    VIEW: "Agent 查看屏幕",
    DESKTOP: "Agent 操作桌面",
    FILE: "Agent 操作文件",
    EXEC: "Agent 执行命令",
    SYSTEM: "Agent 读取系统信息",
    AGENT_TAKEOVER: "Agent 正在接管",
}


def _basename(path: str) -> str:
    name = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    if len(name) > 28:
        name = name[:25] + "…"
    return name


@dataclass(frozen=True)
class OperationSpec:
    kind: str
    label: str
    gate: bool = False       # blocked while the user has taken over
    gui_input: bool = False  # mouse/keyboard: starts a GUI session


def _spec(kind: str, detail: str = "", *, gate: bool = False,
          gui_input: bool = False) -> OperationSpec:
    label = _LABELS[kind]
    if detail:
        label = f"{label} · {detail}"
    return OperationSpec(kind, label, gate=gate, gui_input=gui_input)


def classify(method: str, path: str,
             query: Mapping[str, str] | None = None) -> OperationSpec | None:
    """Map an HTTP request to its bubble operation, or None for
    requests that must not change the display (/health, the control
    endpoints themselves, unknown paths)."""
    method = (method or "").upper()
    path = "/" + (path or "").strip("/")
    query = query or {}

    if path in ("/health", "/gui/control-state", "/gui/wait-resume",
                "/gui/request-resume"):
        return None
    if path == "/system":
        return _spec(SYSTEM)
    if path == "/snapshot":
        return _spec(VIEW)
    if path == "/screenshot":
        return _spec(VIEW)
    if path in ("/exec", "/exec/stream") or path.startswith("/tasks/"):
        return _spec(EXEC)
    if path == "/system/processes":
        return _spec(SYSTEM)
    if path.startswith("/files/"):
        return _classify_file(method, path, query)
    if path in ("/gui/screen", "/gui/windows", "/gui/elements",
                "/wait"):
        return _spec(VIEW)
    if path in ("/gui/move", "/gui/click", "/gui/drag", "/gui/scroll",
                "/gui/type", "/gui/key", "/gui/element/click",
                "/gui/window-action", "/gui/window-close",
                "/gui/sequence"):
        return _spec(AGENT_TAKEOVER, gate=True, gui_input=True)
    if path in ("/gui/focus", "/gui/launch", "/gui/element/focus"):
        return _spec(DESKTOP, gate=True)
    if path == "/intent":
        # Intent lanes self-gate per capability (takeover check +
        # serial inside the handler); bubble shows desktop work.
        return _spec(DESKTOP, gate=False)
    if path.startswith("/clipboard/virtual"):
        # Own virtual slot: no fight with owner; paste is GUI input.
        if path.endswith("/paste"):
            return _spec(AGENT_TAKEOVER, gate=True, gui_input=True)
        return _spec(DESKTOP, gate=False)
    if path == "/gui/clipboard":
        # Reading the clipboard does not fight the user; writing it
        # does (it can clobber what they just copied).
        return _spec(DESKTOP, gate=(method == "POST"))
    return None


def _classify_file(method: str, path: str,
                   query: Mapping[str, str]) -> OperationSpec:
    name = _basename(query.get("path", ""))
    if path in ("/files/upload-raw",
                "/files/upload-archive"):
        action = "上传"
    elif path in ("/files/download", "/files/download-archive"):
        action = "下载"
    elif path == "/files/list":
        action = "查看目录"
    elif path == "/files/stat":
        action = "查看"
    elif path.startswith("/files/upload-session"):
        if method == "DELETE":
            return _spec(FILE, "删除上传会话")
        action = "上传"
        name = ""  # destination lives in the session, not the URL
    else:
        action = ""
    detail = " ".join(part for part in (action, name) if part)
    return _spec(FILE, detail)


_BUBBLE_TASK_MAX = 18
_SECRET_RE = re.compile(
    r"(?i)(token|secret|password|passwd|api[_-]?key|authorization|"
    r"bearer|cookie|验证码|密码|密钥|口令)\s*[:=]?\s*\S+")
_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\[^\s]+|\\\\[^\s]+|/(?:[\w.\-]+/)+[\w.\-]*)")
_URL_RE = re.compile(r"(?i)\b(?:https?|ftp)://\S+|\b[\w.\-]+@[\w.\-]+\.[A-Za-z]{2,}\b")
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{24,}\b")


def sanitize_bubble_task(text: object) -> str:
    """Short owner-facing task/intent for bubble: one line, capped,
    paths/URLs/emails/secret-looking values removed."""
    out = " ".join(str(text or "").split())
    out = "".join(ch for ch in out if ch.isprintable())
    out = _URL_RE.sub("", out)
    out = _PATH_RE.sub("", out)
    out = _SECRET_RE.sub("", out)
    out = _LONG_TOKEN_RE.sub("", out)
    out = re.sub(r"\d+(?:\.\d+)?\s*%", "", out)
    out = " ".join(out.split()).strip(" ·-|:：,，;；")
    if len(out) > _BUBBLE_TASK_MAX:
        out = out[:_BUBBLE_TASK_MAX - 1].rstrip() + "…"
    return out


@dataclass
class Operation:
    id: int
    spec: OperationSpec
    started_at: float
    label: str = ""
    agent_name: str = ""
    is_subagent: bool = False
    task_label: str = ""
    updated_at: float = 0.0  # last progress signal (file chunks)

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.spec.label


@dataclass(frozen=True)
class DisplayState:
    kind: str
    text: str
    dot: str = "blue"    # blue | red | amber | grey | white_red
    halo: str = "none"   # none | blue | amber | red (bubble halo)
    clickable: bool = False
    idle: bool = False
    hidden: bool = False
    # Bubble body is only "who · task" (subagent marker folded
    # into the task side); elapsed time sits astride the broken top border and
    # the current operation astride the bottom, never in the body.
    # ``label`` stays the internal state phrase (panel/tests).
    # Two independent colour channels, never conflated:
    #   dot (task status): green running | blue waiting |
    #     red blocked/failed/needs-reconciliation | gray stale
    #   border+background (app status): blue normal |
    #     green recovered/available | red paused/error/locked
    agent: str = ""
    task: str = ""
    label: str = ""
    duration_seconds: float | None = None
    task_status: str = "running"  # running|waiting|blocked|stale
    app_status: str = "normal"    # normal|recovered|paused|error
    operation: str = ""

    @property
    def duration_text(self) -> str:
        if self.duration_seconds is None:
            return ""
        return format_duration(self.duration_seconds)


IDLE_DISPLAY = DisplayState(IDLE, "", dot="grey", idle=True,
                            hidden=True, task_status="stale")

_KIND_LABELS = {
    VIEW: "查看屏幕", DESKTOP: "操作桌面", FILE: "操作文件",
    EXEC: "执行命令", SYSTEM: "读取系统",
    AGENT_TAKEOVER: "操作桌面",
}


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    if total >= 3600:
        return f"{total // 3600}:{total % 3600 // 60:02d}:" \
               f"{total % 60:02d}"
    return f"{total // 60:02d}:{total % 60:02d}"


# Legacy dot classes -> task status.  App status is separate and
# defaults to normal; only takeover/resume change it.
_TASK_BY_DOT = {"amber": "waiting", "red": "blocked",
                "grey": "stale", "gray": "stale"}
_DOT_BY_TASK = {"running": "green", "waiting": "blue",
                "blocked": "red", "stale": "grey"}


def _bubble(kind: str, agent: str, label: str,
            duration: float | None, *, dot: str = "blue",
            halo: str = "none", clickable: bool = False,
            idle: bool = False, task: str = "",
            operation: str = "", marker: str = "",
            app_status: str = "normal") -> DisplayState:
    """Compose one bubble: body who·task, duration/operation are
    border-break-only, dot=task status, border=app status."""
    task = sanitize_bubble_task(task)
    if task == label:
        task = ""
    marker = sanitize_bubble_task(marker)
    task_side = "·".join(p for p in (marker, task) if p)
    parts = [p for p in (agent, task_side) if p] or ["Agent"]
    op = sanitize_bubble_task(operation or label)[:12]
    task_status = _TASK_BY_DOT.get(dot, "running")
    return DisplayState(
        kind, " · ".join(parts), dot=_DOT_BY_TASK[task_status],
        halo=halo, clickable=clickable, idle=idle, agent=agent,
        task=task, label=label, duration_seconds=duration,
        task_status=task_status, app_status=app_status,
        operation=op)


def should_trigger_takeover(event: str, *, injected: bool,
                            session_active: bool,
                            move_distance: float = 0.0,
                            move_threshold: float = 12.0) -> bool:
    """Pure trigger decision for one physical-input event.

    Injected events (the Agent's own SendInput) never trigger, and
    neither does the user using their own computer outside an Agent
    GUI session.  Clicks/keys/scroll trigger immediately; mouse move
    must travel beyond the threshold so a bumped desk does not lock
    the Agent out.
    """
    if injected or not session_active:
        return False
    if event in ("click", "key", "scroll"):
        return True
    if event == "move":
        return move_distance >= move_threshold
    return False


def sanitize_resume_reason(reason: object) -> str:
    """Plain-text-only, single-line, length-capped dialog reason."""
    text = " ".join(str(reason or "").split())
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:RESUME_REQUEST_REASON_MAX]


class ActivityManager:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 hold_seconds: float = 1.5, alert_hold_seconds: float = 2.5,
                 breath_seconds: float = 1.2, session_window: float = 60.0,
                 move_threshold: float = 12.0,
                 resume_grace: float = 1.0,
                 file_stall_seconds: float = 120.0) -> None:
        self._clock = clock
        self.hold_seconds = hold_seconds
        self.alert_hold_seconds = alert_hold_seconds
        self.breath_seconds = breath_seconds
        self.session_window = session_window
        self.move_threshold = move_threshold
        self.resume_grace = resume_grace
        # A file transfer with no chunk progress this long is a
        # dead/abandoned request (client gone, handler waiting on
        # body): stop showing it on the bubble. The op stays
        # tracked; fresh progress shows it again.
        self.file_stall_seconds = file_stall_seconds

        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._ids = itertools.count(1)
        self._ops: dict[int, Operation] = {}
        self._recent: tuple[DisplayState, float] | None = None
        self._alert: tuple[DisplayState, float] | None = None

        self._state = "normal"  # normal | user_takeover | resuming
        # Control epoch: increments on every user takeover and every
        # resume, so an Agent holding coordinates from before the
        # handover can be told its assumptions are stale (409
        # STALE_EPOCH) instead of clicking blindly.
        self._epoch = 0
        self._lock_since_wall: float | None = None
        self._resume_deadline: float | None = None
        self._resume_generation = 0
        self._takeover_enabled = True
        # Agent resume request ("申请恢复"): the bubble is
        # capture-excluded, so a user on remote desktop (UU etc.)
        # cannot see/click it.  The Agent may ask once; a normal
        # capturable dialog lets the user allow/deny.
        self._rr_enabled = True
        self._rr_state = "none"  # none | pending | denied | dismissed
        self._rr_reason = ""
        self._rr_deadline: float | None = None  # dialog auto-close
        self._rr_cooldown_until = 0.0
        self._rr_generation = 0

        self._last_gui_input_at = float("-inf")
        self._move_anchor: tuple[float, float] | None = None
        self._move_anchor_at = float("-inf")

        self._listeners: list[Callable[[ActivityManager], None]] = []
        # Set on every state change so renderers can wait
        # event-driven instead of polling display().
        self.changed = threading.Event()
        self.on_user_takeover: Callable[[], None] | None = None

    # ------------------------------------------------------------ listeners
    def add_listener(self, fn: Callable[[ActivityManager], None]) -> None:
        with self._lock:
            self._listeners.append(fn)

    def _notify(self) -> None:
        self.changed.set()
        for fn in list(self._listeners):
            try:
                fn(self)
            except Exception:
                pass

    # ------------------------------------------------------------ operations
    def begin(self, spec: OperationSpec | None,
              agent_name: str = "",
              is_subagent: bool = False,
              task_label: str = "") -> Operation | None:
        if spec is None:
            return None
        with self._lock:
            op = Operation(next(self._ids), spec, self._clock(),
                           agent_name=agent_name,
                           is_subagent=is_subagent,
                           task_label=sanitize_bubble_task(task_label),
                           updated_at=self._clock())
            self._ops[op.id] = op
            if spec.gui_input:
                self._last_gui_input_at = op.started_at
                self._reset_move_anchor()
        self._notify()
        return op

    def begin_request(self, method: str, path: str,
                      query: Mapping[str, str] | None = None,
                      agent_name: str = "",
                      is_subagent: bool = False,
                      task_label: str = "",
                      ) -> Operation | None:
        return self.begin(classify(method, path, query),
                          agent_name=agent_name,
                          is_subagent=is_subagent,
                          task_label=task_label)

    def begin_background(self, kind: str, label: str = "") -> Operation:
        return self.begin(OperationSpec(kind, label or _LABELS[kind]))

    def update_label(self, op: Operation | None, label: str) -> None:
        if op is None:
            return
        with self._lock:
            if op.id in self._ops:
                op.label = label
                op.updated_at = self._clock()
        self._notify()

    def finish(self, op: Operation | None, status: int | None = None,
               *, path: str = "") -> None:
        if op is None:
            return
        now = self._clock()
        with self._lock:
            if self._ops.pop(op.id, None) is None:
                return
            if op.spec.gui_input:
                self._last_gui_input_at = now
                self._reset_move_anchor()
            if status in (401, 429) or (
                    status == 403 and not path.startswith("/gui/element")):
                self._alert = ((UNAUTHORIZED, op.agent_name,
                                "未授权", op.started_at,
                                op.task_label),
                               now + self.alert_hold_seconds)
            elif status is not None and status >= 400 and status != 423:
                self._alert = ((FAILED, op.agent_name, "操作失败",
                                op.started_at, op.task_label),
                               now + self.alert_hold_seconds)
            else:
                hold = self.hold_seconds
                if op.spec.kind == AGENT_TAKEOVER:
                    hold = max(hold, self.breath_seconds,
                               op.started_at + self.breath_seconds - now)
                self._recent = (op, now + max(hold, 0.0))
        self._notify()

    def _op_candidate(self, op: Operation, now: float) -> tuple:
        """(rank, DisplayState) for an in-flight/recent operation."""
        dur = now - op.started_at
        if op.spec.kind == AGENT_TAKEOVER:
            return 1, _bubble(AGENT_TAKEOVER, op.agent_name,
                              "操作桌面", dur, halo="blue",
                              task=op.task_label,
                              marker="子代理" if op.is_subagent else "")
        if op.is_subagent:
            return 4, _bubble("subagent", op.agent_name,
                              "子代理", dur, task=op.task_label,
                              operation=_KIND_LABELS.get(
                                  op.spec.kind, "操作"),
                              marker="子代理")
        return 5, _bubble(op.spec.kind, op.agent_name,
                          _KIND_LABELS.get(op.spec.kind, "操作"),
                          dur, task=op.task_label)

    # ------------------------------------------------------------ display
    def display(self, now: float | None = None) -> DisplayState:
        now = self._clock() if now is None else now
        self.tick(now)
        with self._lock:
            if self._state == "user_takeover":
                return DisplayState(
                    USER_TAKEOVER, "Agent", dot="blue",
                    halo="amber", clickable=True,
                    label="用户接管中", task_status="waiting",
                    app_status="paused",
                    operation="点击继续",
                    duration_seconds=(time.time()
                                      - self._lock_since_wall)
                    if self._lock_since_wall else None)
            if self._state == "resuming":
                return _bubble(RESUMING, "", "即将继续", None,
                               app_status="recovered")
            candidates: list[tuple[int, int, float, DisplayState]] = []
            for op in self._ops.values():
                if op.spec.kind == FILE and now - max(
                        op.updated_at, op.started_at) \
                        > self.file_stall_seconds:
                    continue  # stalled transfer, not live work
                rank, disp = self._op_candidate(op, now)
                candidates.append((rank, -_PRIORITY.get(op.spec.kind, 0),
                                   op.started_at, disp))
            if self._recent is not None and now < self._recent[1]:
                op = self._recent[0]
                rank, disp = self._op_candidate(op, now)
                # Finished work only fills the hold gap; anything
                # actually in flight outranks it.
                candidates.append((5, 0, op.started_at, disp))
            if self._alert is not None and now < self._alert[1]:
                kind, agent, label, started, task = self._alert[0]
                candidates.append((3, 0, started, _bubble(
                    kind, agent, label, now - started,
                    dot="red", halo="red", task=task)))
            for rank, started, disp in _external_candidates():
                candidates.append((rank, 0, started, disp))
            if not candidates:
                return IDLE_DISPLAY
            candidates.sort(key=lambda c: (c[0], c[1], c[2]))
            return candidates[0][3]

    def next_display_deadline(self,
                              now: float | None = None) -> float | None:
        """Next self-driven display change.  Active bubble ticks
        every second (runtime layer); holds/resume as before."""
        now = self._clock() if now is None else now
        with self._lock:
            if self._state == "resuming":
                return self._resume_deadline
            if self._state == "user_takeover":
                # Astride duration ticks every second.
                tick = now + 1.0
                return min(tick, self._rr_deadline) \
                    if self._rr_deadline else tick
            recent_live = self._recent is not None \
                and now < self._recent[1]
            alert_live = self._alert is not None \
                and now < self._alert[1]
            if not self._ops and not recent_live \
                    and not alert_live \
                    and not _external_candidates():
                return None
            deadlines = [now + 1.0]
            for op in self._ops.values():
                if op.spec.kind == FILE:
                    stall_at = max(op.updated_at, op.started_at) \
                        + self.file_stall_seconds
                    if stall_at > now:
                        deadlines.append(stall_at)
            if self._alert is not None and now < self._alert[1]:
                deadlines.append(self._alert[1])
            if self._recent is not None and now < self._recent[1]:
                deadlines.append(self._recent[1])
            return min(deadlines)

    # ------------------------------------------------------------ lock state
    @property
    def state_name(self) -> str:
        with self._lock:
            return self._state

    @property
    def takeover_enabled(self) -> bool:
        with self._lock:
            return self._takeover_enabled

    @property
    def lock_since_wall(self) -> float | None:
        with self._lock:
            return self._lock_since_wall

    @property
    def epoch(self) -> int:
        with self._lock:
            return self._epoch

    def bump_epoch(self) -> None:
        """Lease fencing merged into the control epoch (0.10.37):
        a GUI lease release (idle expiry, force-release, task
        finish, takeover) stales expected_epoch so the old
        holder's queued/coordinate-based writes are rejected.
        Acquiring from nobody does NOT bump — the acquirer's own
        snapshot epoch must stay valid for its first write."""
        with self._lock:
            self._epoch += 1

    def check_epoch(self, expected: int | None) -> None:
        """Reject a GUI-mutating request carrying a stale epoch.

        Requests without an epoch keep working (backward compatible);
        a mismatched one gets 409 STALE_EPOCH with the current epoch
        and the re-confirm instruction.  The takeover lock (423) is
        checked before this by the gate dependency."""
        if expected is None:
            return
        with self._lock:
            current = self._epoch
        if int(expected) != current:
            raise HTTPException(status_code=409, detail={
                "ok": False,
                "code": "STALE_EPOCH",
                "message": STALE_EPOCH_INSTRUCTION,
                "instruction": STALE_EPOCH_INSTRUCTION,
                "epoch": current,
                "expected_epoch": int(expected),
            })

    def is_locked(self) -> bool:
        """True while GUI-mutating requests must be rejected
        (including the 1s resume grace)."""
        with self._lock:
            return self._state != "normal"

    def set_takeover_enabled(self, enabled: bool) -> None:
        with self._cond:
            self._takeover_enabled = bool(enabled)
            if not enabled and self._state != "normal":
                # Turning the feature off must never leave the Agent
                # locked out with no bubble to click.
                self._state = "normal"
                self._epoch += 1
                self._lock_since_wall = None
                self._resume_deadline = None
                self._resume_generation += 1
                self._clear_resume_request_locked()
                self._cond.notify_all()
        self._notify()

    def _session_active_locked(self, now: float) -> bool:
        if any(op.spec.gui_input for op in self._ops.values()):
            return True
        return now - self._last_gui_input_at <= self.session_window

    def _reset_move_anchor(self) -> None:
        self._move_anchor = None
        self._move_anchor_at = float("-inf")

    def note_physical_input(self, event: str, *, injected: bool = False,
                            x: float | None = None,
                            y: float | None = None,
                            now: float | None = None) -> bool:
        """Feed one low-level-hook event.  Returns True when this
        event flipped the lock into user_takeover."""
        now = self._clock() if now is None else now
        triggered = False
        with self._lock:
            if not self._takeover_enabled or injected:
                return False
            if self._state == "user_takeover":
                return False
            if self._state == "resuming":
                # A deliberate click/key during the grace period means
                # the user changed their mind; mouse drift away from
                # the bubble does not.
                if event in ("click", "key"):
                    self._state = "user_takeover"
                    self._resume_deadline = None
                    self._resume_generation += 1
                    triggered = True
                else:
                    return False
            else:
                distance = 0.0
                if event == "move" and x is not None and y is not None:
                    if (self._move_anchor is None
                            or now - self._move_anchor_at > 1.0):
                        self._move_anchor = (x, y)
                        self._move_anchor_at = now
                    else:
                        ax, ay = self._move_anchor
                        distance = ((x - ax) ** 2 + (y - ay) ** 2) ** 0.5
                if not should_trigger_takeover(
                        event, injected=injected,
                        session_active=self._session_active_locked(now),
                        move_distance=distance,
                        move_threshold=self.move_threshold):
                    return False
                self._state = "user_takeover"
                triggered = True
            if triggered:
                self._epoch += 1
                self._lock_since_wall = time.time()
                self._reset_move_anchor()
                # Fresh lock: previous request/cooldown do not carry.
                self._clear_resume_request_locked()
        if triggered:
            # Owner takeover revokes every GUI lease (0.10.34):
            # after resume nobody auto-regains the desktop.
            gui_lease.release(reason="owner_takeover")
            self._notify()
            if self.on_user_takeover is not None:
                try:
                    self.on_user_takeover()
                except Exception:
                    pass
        return triggered

    def request_resume(self, now: float | None = None) -> bool:
        """Bubble/tray click: unlock after the grace period."""
        now = self._clock() if now is None else now
        with self._lock:
            if self._state != "user_takeover":
                return False
            self._state = "resuming"
            self._resume_deadline = now + self.resume_grace
            self._resume_generation += 1
            generation = self._resume_generation
            # Bubble/tray/allow all land here: close any dialog.
            self._clear_resume_request_locked()
        timer = threading.Timer(self.resume_grace,
                                self._complete_resume, args=(generation,))
        timer.daemon = True
        timer.start()
        self._notify()
        return True

    # ------------------------------------------------ resume request
    def _clear_resume_request_locked(self) -> None:
        self._rr_state = "none"
        self._rr_reason = ""
        self._rr_deadline = None
        self._rr_cooldown_until = 0.0
        self._rr_generation += 1

    def set_resume_request_enabled(self, enabled: bool) -> None:
        with self._cond:
            self._rr_enabled = bool(enabled)
            if not enabled and self._rr_state == "pending":
                self._rr_state = "dismissed"
                self._rr_deadline = None
                self._rr_generation += 1
                self._cond.notify_all()
        self._notify()

    @property
    def resume_request_enabled(self) -> bool:
        with self._lock:
            return self._rr_enabled

    def resume_request_snapshot(self,
                                now: float | None = None) -> dict:
        now = self._clock() if now is None else now
        with self._lock:
            snap = {
                "state": self._rr_state,
                "enabled": self._rr_enabled,
                "reason": self._rr_reason if self._rr_state == "pending"
                else "",
                "cooldown_remaining_seconds": round(
                    max(0.0, self._rr_cooldown_until - now), 1),
                "expires_in_seconds": round(
                    max(0.0, self._rr_deadline - now), 1)
                if self._rr_deadline is not None else None,
            }
            return snap

    def agent_request_resume(self, reason: object = "",
                             now: float | None = None) -> dict:
        """Agent asks to continue while paused.  Shows the dialog
        (via overlay listener wake) at most once per cooldown."""
        now = self._clock() if now is None else now
        clean = sanitize_resume_reason(reason)
        with self._cond:
            base = {"ok": True, "state": self._state,
                    "wait_endpoint": WAIT_ENDPOINT,
                    "request_endpoint": REQUEST_RESUME_ENDPOINT}
            if self._state != "user_takeover":
                return {**base, "status": "not_locked",
                        "resume_request": self.resume_request_snapshot(now),
                        "instruction": "当前没有用户接管暂停，无需申请恢复。"}
            if not self._rr_enabled:
                return {**base, "status": "disabled",
                        "resume_request": self.resume_request_snapshot(now),
                        "instruction": "用户已关闭「允许 Agent 申请恢复」。"
                                       "继续用 /gui/wait-resume 等待。"}
            if self._rr_state == "pending":
                return {**base, "status": "pending",
                        "resume_request": self.resume_request_snapshot(now),
                        "instruction": "申请已在等待用户确认，不要重复申请；"
                                       "用 /gui/wait-resume 等结果。"}
            cooldown = self._rr_cooldown_until - now
            if cooldown > 0:
                return {**base, "status": self._rr_state,
                        "resume_request": self.resume_request_snapshot(now),
                        "instruction": DENIED_INSTRUCTION}
            self._rr_state = "pending"
            self._rr_reason = clean
            self._rr_deadline = now + RESUME_REQUEST_TIMEOUT
            self._rr_generation += 1
            generation = self._rr_generation
            result = {**base, "status": "pending",
                      "resume_request": self.resume_request_snapshot(now),
                      "instruction": "已弹窗申请恢复。用 /gui/wait-resume "
                                     "等用户允许/拒绝，不要重复申请。"}
        timer = threading.Timer(RESUME_REQUEST_TIMEOUT,
                                self._expire_resume_request,
                                args=(generation,))
        timer.daemon = True
        timer.start()
        self._notify()
        return result

    def _expire_resume_request(self, generation: int) -> None:
        with self._cond:
            if (self._rr_state != "pending"
                    or generation != self._rr_generation):
                return
            self._rr_state = "dismissed"
            self._rr_deadline = None
            self._rr_cooldown_until = (
                self._clock() + RESUME_REQUEST_DISMISS_COOLDOWN)
            self._cond.notify_all()
        self._notify()

    def resolve_resume_request(self, action: str,
                               now: float | None = None) -> bool:
        """Dialog buttons: allow / deny / dismiss (close, Esc)."""
        now = self._clock() if now is None else now
        if action == "allow":
            # Existing bubble/tray resume path (grace + wake).
            return self.request_resume(now)
        with self._cond:
            if self._rr_state != "pending":
                return False
            if action == "deny":
                self._rr_state = "denied"
                self._rr_cooldown_until = (
                    now + RESUME_REQUEST_DENY_COOLDOWN)
            elif action == "dismiss":
                self._rr_state = "dismissed"
                self._rr_cooldown_until = (
                    now + RESUME_REQUEST_DISMISS_COOLDOWN)
            else:
                return False
            self._rr_deadline = None
            self._rr_generation += 1
            self._cond.notify_all()
        self._notify()
        return True

    def tick(self, now: float | None = None) -> None:
        """Finalise a due resume (also driven by a timer, so waiters
        wake even when nothing is rendering)."""
        now = self._clock() if now is None else now
        with self._lock:
            due = (self._state == "resuming"
                   and self._resume_deadline is not None
                   and now >= self._resume_deadline)
            generation = self._resume_generation
        if due:
            self._complete_resume(generation)

    def _complete_resume(self, generation: int) -> None:
        with self._cond:
            if (self._state != "resuming"
                    or generation != self._resume_generation):
                return
            self._state = "normal"
            self._epoch += 1
            self._lock_since_wall = None
            self._resume_deadline = None
            # The GUI session is over: the user moving their own mouse
            # before the Agent's next input must not re-lock it.
            self._last_gui_input_at = float("-inf")
            self._reset_move_anchor()
            self._recent = None
            self._alert = None
            self._cond.notify_all()
        self._notify()

    def control_state(self) -> dict:
        with self._lock:
            state = self._state
            out = {
                "ok": True,
                "state": state,
                "locked": state != "normal",
                "epoch": self._epoch,
                "takeover_pause_enabled": self._takeover_enabled,
                "locked_since": self._lock_since_wall,
                "wait_endpoint": WAIT_ENDPOINT,
                "request_endpoint": REQUEST_RESUME_ENDPOINT,
                "resume_request": self.resume_request_snapshot(),
            }
            if state != "normal":
                out["code"] = "USER_TAKEOVER"
                out["instruction"] = USER_TAKEOVER_INSTRUCTION
            return out

    def wait_resume(self, timeout: float = 30.0) -> dict:
        """Long-poll until the user lets the Agent continue, or a
        resume request is denied/dismissed (wake early so the Agent
        knows not to re-ask during cooldown)."""
        timeout = max(0.0, min(60.0, float(timeout)))
        deadline = time.monotonic() + timeout
        outcome = None
        with self._cond:
            while self._state != "normal":
                now = self._clock()
                if (self._rr_state in ("denied", "dismissed")
                        and self._rr_cooldown_until > now):
                    outcome = self._rr_state
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                # Wake at cooldown end too, then keep waiting.
                if self._rr_cooldown_until > now:
                    remaining = min(remaining,
                                    self._rr_cooldown_until - now)
                self._cond.wait(timeout=remaining)
            state = self._state
            epoch = self._epoch
            snap = self.resume_request_snapshot()
        resumed = state == "normal"
        if resumed:
            outcome = "resumed"
        elif outcome is None:
            outcome = "timeout"
        return {
            "ok": True,
            "state": state,
            "resumed": resumed,
            "epoch": epoch,
            "outcome": outcome,
            "resume_request": snap,
            "instruction": (
                RESUMED_INSTRUCTION if resumed
                else DENIED_INSTRUCTION if outcome in ("denied",
                                                       "dismissed")
                else USER_TAKEOVER_INSTRUCTION),
            "wait_endpoint": WAIT_ENDPOINT,
            "request_endpoint": REQUEST_RESUME_ENDPOINT,
        }

    def reset(self) -> None:
        """Test helper: back to a pristine normal state."""
        with self._cond:
            self._ops.clear()
            self._epoch = 0
            self._recent = None
            self._alert = None
            self._state = "normal"
            self._lock_since_wall = None
            self._resume_deadline = None
            self._resume_generation += 1
            self._clear_resume_request_locked()
            self._last_gui_input_at = float("-inf")
            self._reset_move_anchor()
            self._cond.notify_all()
        self._notify()


# Process-wide manager: the service process is the authority.
manager = ActivityManager()
gui_lease._on_epoch_bump = manager.bump_epoch


def user_takeover_error() -> HTTPException:
    # Conflict hint (0.10.31): say WHO holds the desktop. This is
    # the owner, not another agent — waiting for another task to
    # finish will not help; only the owner resuming does.
    return HTTPException(status_code=423, detail={
        "ok": False,
        "code": "USER_TAKEOVER",
        "conflict_kind": "user_takeover",
        "holder": "owner",
        "do_not_retry": True,
        "epoch": manager.epoch,
        "message": USER_TAKEOVER_INSTRUCTION,
        "instruction": USER_TAKEOVER_INSTRUCTION,
        "wait_endpoint": WAIT_ENDPOINT,
        "request_endpoint": REQUEST_RESUME_ENDPOINT,
    })


async def require_agent_control(request: Request) -> None:
    """FastAPI dependency for GUI-mutating routes.  Listed after
    require_auth so unauthenticated callers still get 401, never
    lock-state details.  Lock (423) wins over a stale epoch (409);
    the epoch may arrive as the X-FastMesh-Expected-Epoch header
    (any gated route) or an expected_epoch body field (checked in
    the handler)."""
    if manager.is_locked():
        if request is not None:
            from .security import identity_from_request
            identity = identity_from_request(request)
            if identity is not None:
                presence_store.counter(identity.agent_id,
                                       "takeover_rejections")
        raise user_takeover_error()
    if request is not None:
        raw = request.headers.get("x-fastmesh-expected-epoch")
        if raw is not None:
            try:
                expected = int(raw)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="X-FastMesh-Expected-Epoch must be an integer"
                ) from None
            manager.check_epoch(expected)


class ActivityMiddleware:
    """Pure ASGI middleware: classify, track in-flight until the
    response body is fully sent (streaming exec / file downloads keep
    their label), and stamp the control state on every response."""

    def __init__(self, app, mgr: ActivityManager | None = None) -> None:
        self.app = app
        self.manager = mgr or manager

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        query = {
            k: v[0] for k, v in urllib.parse.parse_qs(
                scope.get("query_string", b"").decode("utf-8", "replace")
            ).items() if v
        }
        agent_name = ""
        is_subagent = False
        task_label = ""
        try:
            from .security import identity_from_headers
            hdrs = {k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in scope.get("headers", [])}
            _client = scope["client"][0] if scope.get("client") \
                else ""
            identity = identity_from_headers(
                hdrs, client_ip=_client or None)
            if identity is not None:
                agent_name = identity.display_name
                task_label = urllib.parse.unquote(
                    hdrs.get("x-fastmesh-intent") or "")
                _tid = hdrs.get("x-fastmesh-task") or ""
                if not task_label and not _tid:
                    from .protocol import store as _pstore2
                    _live = [t for t in _pstore2.list_tasks()
                             if t.get("owner_agent_id")
                             == identity.agent_id
                             and t.get("status") in
                             ("registered", "active")]
                    if _live:
                        task_label = max(
                            _live, key=lambda t:
                            t.get("last_activity_at")
                            or t.get("created_at") or 0
                        ).get("title") or ""
                if _tid:
                    from .protocol import store as _pstore
                    _task = _pstore.get_task(_tid)
                    if _task:
                        if not task_label:
                            task_label = _task.get("title") or ""
                        if (_task.get("parent_task_id")
                                or _task.get("claimed_actor_id")):
                            is_subagent = True
        except Exception:
            agent_name = ""
        op = self.manager.begin_request(
            scope.get("method", ""), path, query,
            agent_name=agent_name, is_subagent=is_subagent,
            task_label=task_label)
        if op is not None:
            scope["fastmesh_activity_op"] = op
            scope.setdefault("state", {})["fastmesh_activity_op"] = op
        status: int | None = None
        finished = False

        def finish(code: int | None) -> None:
            nonlocal finished
            if not finished:
                finished = True
                self.manager.finish(op, code, path=path)

        async def send_wrapper(message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [(k, v) for k, v in message.get("headers", [])
                           if k.lower() not in
                           (b"x-fastmesh-control-state",
                            b"x-fastmesh-control-epoch")]
                headers.append((b"x-fastmesh-control-state",
                                self.manager.state_name.encode()))
                headers.append((b"x-fastmesh-control-epoch",
                                str(self.manager.epoch).encode()))
                message = {**message, "headers": headers}
            await send(message)
            if (message["type"] == "http.response.body"
                    and not message.get("more_body", False)):
                finish(status)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            finish(status if status is not None else 500)
            raise
        finally:
            # Disconnects can end the cycle without a final body
            # message reaching us.
            finish(status)


def _external_candidates() -> list[tuple[int, float, DisplayState]]:
    """L3 pending (rank 2) + protocol bubble candidates.
    started_at here is wall time; only used for ordering within
    a rank, duration computed from wall clock."""
    out: list[tuple[int, float, DisplayState]] = []
    wall = time.time()
    try:
        from .intent import confirmations
        for item in confirmations.list_pending():
            started = item.get("created_at") or wall
            out.append((2, started, _bubble(
                "waiting", item.get("agent_display_name") or "",
                "等你批准", wall - started, dot="amber")))
    except Exception:
        pass
    try:
        from .protocol import store
        for cand in store.bubble_candidates():
            started = cand.get("started_at") or wall
            out.append((cand["rank"], started, _bubble(
                cand["kind"], cand.get("display_name") or "",
                cand["label"], wall - started,
                task=cand.get("task") or "",
                operation=cand.get("operation") or "",
                marker=cand.get("marker") or "",
                dot=cand.get("dot") or "blue",
                halo="red" if cand.get("dot") == "red" else "none",
                idle=cand["kind"] == "stale")))
    except Exception:
        pass
    return out

"""Event bus + Trae CN adapter tests."""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from fastmesh1211 import adapters, events
from fastmesh1211.app import create_app
from fastmesh1211.core import settings
from fastmesh1211.events import EventBus

AUTH = {"X-FastMesh-Agent-Id": "unit-test"}


@pytest.fixture()
def bus(tmp_path):
    return EventBus(data_dir=tmp_path)


def test_bus_ingest_query_filter(bus):
    bus.ingest({"source": "trae-cn", "type": "trae.task_stop",
                "session_id": "s1", "cwd": "D:/proj",
                "payload": {"session_id": "s1"}})
    bus.ingest({"source": "trae-cn", "type": "trae.notification",
                "payload": {"notification_type": "permission"}})
    bus.ingest({"source": "other", "type": "x.done", "payload": {}})

    all_events = bus.query()
    assert [e["id"] for e in all_events] == [1, 2, 3]
    assert all_events[0]["session_id"] == "s1"
    assert all_events[0]["cwd"] == "D:/proj"
    assert [e["id"] for e in bus.query(since=1)] == [2, 3]
    assert [e["id"] for e in bus.query(source="trae-cn")] == [1, 2]
    assert [e["id"] for e in bus.query(type="trae.task_stop")] == [1]
    assert bus.latest_id() == 3


def test_bus_persistence_recovery(tmp_path):
    first = EventBus(data_dir=tmp_path)
    first.ingest({"source": "trae-cn", "type": "trae.task_stop",
                  "payload": {}})
    first.ingest({"source": "trae-cn", "type": "trae.notification",
                  "payload": {}})

    second = EventBus(data_dir=tmp_path)
    assert [e["id"] for e in second.query()] == [1, 2]
    # IDs keep increasing across restarts, never reused.
    event = second.ingest({"source": "trae-cn",
                           "type": "trae.task_stop", "payload": {}})
    assert event["id"] == 3


def test_bus_drains_inbox_fallback(bus, tmp_path):
    inbox = events.inbox_path(tmp_path)
    inbox.write_text(
        json.dumps({"source": "trae-cn", "type": "trae.task_stop",
                    "session_id": "s9", "payload": {"a": 1}}) + "\n"
        + "not json\n",
        encoding="utf-8")
    drained = bus.query()
    assert len(drained) == 1
    assert drained[0]["session_id"] == "s9"
    assert not inbox.exists() or inbox.stat().st_size == 0


def test_bus_drains_unique_inbox_files(bus, tmp_path):
    drop = events.inbox_dir(tmp_path)
    drop.mkdir(parents=True, exist_ok=True)
    (drop / "111-aaaa.jsonl").write_text(
        json.dumps({"source": "a", "type": "a.done",
                    "dedupe_key": "a|s1", "session_id": "s1",
                    "payload": {}}) + "\n", encoding="utf-8")
    (drop / "222-bbbb.jsonl").write_text(
        json.dumps({"source": "a", "type": "a.done",
                    "dedupe_key": "a|s1", "session_id": "s1",
                    "payload": {}}) + "\n", encoding="utf-8")
    (drop / "333-cccc.jsonl").write_text(
        json.dumps({"source": "a", "type": "a.done2",
                    "dedupe_key": "a|s2", "payload": {}}) + "\n",
        encoding="utf-8")
    events.inbox_path(tmp_path).write_text(
        json.dumps({"source": "a", "type": "legacy", "payload": {}}) + "\n",
        encoding="utf-8")
    assert [e["type"] for e in bus.query()] == [
        "legacy", "a.done", "a.done2"]
    assert [p.name for p in drop.glob("*.jsonl")] == []


def test_hook_and_plugin_use_unique_inbox_files():
    ps = adapters._render_hook_script(
        "WorkBuddy", "workbuddy", "workbuddy.notification")
    assert "$InboxDir" in ps and "NewGuid()" in ps
    assert "$inbox = Join-Path $InboxDir" in ps
    js = adapters._render_opencode_plugin()
    assert "INBOX_DIR" in js and "process.pid" in js
    assert "mkdir(INBOX_DIR" in js


def test_bus_wait_wakes_on_ingest(bus):
    bus.ingest({"source": "a", "type": "a.done", "payload": {}})
    result = {}

    def waiter():
        t0 = time.monotonic()
        result["events"] = bus.wait(since=1, timeout=5)
        result["elapsed"] = time.monotonic() - t0

    th = threading.Thread(target=waiter)
    th.start()
    time.sleep(0.1)
    bus.ingest({"source": "a", "type": "a.done2", "payload": {}})
    th.join(timeout=5)
    assert [e["id"] for e in result["events"]] == [2]
    # Condition wakeup, not 250ms polling.
    assert result["elapsed"] < 0.35


def test_bus_wait_timeout(bus):
    t0 = time.monotonic()
    assert bus.wait(since=0, timeout=0.3) == []
    assert time.monotonic() - t0 >= 0.3


def test_wait_async_wakes_without_to_thread(bus, monkeypatch):
    import asyncio
    def no_to_thread(*args, **kwargs):
        raise AssertionError("/events/wait must not use to_thread")
    monkeypatch.setattr(asyncio, "to_thread", no_to_thread)

    bus.ingest({"source": "a", "type": "a.anchor", "payload": {}})

    async def run():
        t0 = time.monotonic()
        async def waiter():
            return await bus.wait_async(since=1, timeout=5)
        task = asyncio.create_task(waiter())
        await asyncio.sleep(0.1)
        bus.ingest({"source": "a", "type": "a.done", "payload": {}})
        out = await task
        return out, time.monotonic() - t0

    out, elapsed = asyncio.run(run())
    assert [e["id"] for e in out] == [2]
    assert elapsed < 0.35


def test_events_wait_http_concurrent(client, monkeypatch):
    import asyncio
    def no_to_thread(*args, **kwargs):
        raise AssertionError("/events/wait must not use to_thread")
    monkeypatch.setattr(asyncio, "to_thread", no_to_thread)
    client.post("/events/ingest", json={
        "source": "a", "type": "a.done", "payload": {}})
    results = []

    def waiter():
        results.append(client.get(
            "/events/wait?since=1&timeout=3", headers=AUTH).json())

    threads = [threading.Thread(target=waiter) for _ in range(8)]
    for th in threads:
        th.start()
    time.sleep(0.2)
    client.post("/events/ingest", json={
        "source": "a", "type": "a.done2", "payload": {}})
    for th in threads:
        th.join(timeout=5)
    assert len(results) == 8
    assert all([e["id"] for e in r["events"]] == [2] for r in results)


def test_read_recent_newest_first(bus, tmp_path):
    for i in range(3):
        bus.ingest({"source": "trae-cn", "type": "trae.task_stop",
                    "payload": {"i": i}})
    recent = events.read_recent(tmp_path, limit=2)
    assert [e["id"] for e in recent] == [3, 2]


# -- HTTP layer -------------------------------------------------------

@pytest.fixture()
def client(monkeypatch, tmp_path):
    test_bus = EventBus(data_dir=tmp_path)
    monkeypatch.setattr(events, "bus", test_bus)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    # Device-bound identity for the loopback test client.
    (tmp_path / "agents.json").write_text(json.dumps({
        "agents": {"unit-test": {
            "agent_id": "unit-test", "display_name": "单元测试",
            "tier": "operate", "enabled": True}},
        "audit": [],
        "device_bindings": {"127.0.0.1": {
            "agent_id": "unit-test", "device_name": "test"}},
        "device_rejected": {},
    }), encoding="utf-8")
    return TestClient(create_app(), client=("127.0.0.1", 50000))


def _ingest_headers():
    return {}


def test_ingest_local_only(client):
    body = {"source": "trae-cn", "type": "trae.task_stop", "payload": {}}
    # Loopback hook script: no credential needed.
    resp = client.post("/events/ingest", json=body)
    assert resp.status_code == 200 and resp.json()["id"] == 1
    # An overlay peer (even a bound agent device) cannot ingest.
    peer = TestClient(create_app(), client=("100.99.1.1", 50000))
    assert peer.post("/events/ingest", json=body).status_code == 403


def test_ingest_validation(client):
    headers = _ingest_headers()
    for body in ({"source": "bad source!", "type": "x"},
                 {"source": "trae-cn", "type": "bad type!"},
                 {"source": "trae-cn", "type": "x", "payload": [1]},
                 ["not", "an", "object"]):
        assert client.post("/events/ingest", json=body,
                           headers=headers).status_code == 400


def test_ingest_dedupe_key_idempotent(client):
    body = {"source": "trae-cn", "type": "trae.task_stop",
            "dedupe_key": "trae-cn|s1", "session_id": "s1",
            "payload": {}}
    first = client.post("/events/ingest", json=body).json()
    assert first == {"ok": True, "id": 1, "deduped": False}
    again = client.post("/events/ingest", json=body).json()
    assert again == {"ok": True, "id": 1, "deduped": True}
    other = client.post("/events/ingest", json={
        **body, "dedupe_key": "trae-cn|s2", "session_id": "s2"}).json()
    assert other == {"ok": True, "id": 2, "deduped": False}
    assert [e["id"] for e in client.get("/events",
                                         headers=AUTH).json()["events"]] == \
        [1, 2]


def test_opencode_completion_collapses_to_one(client):
    """session.idle and session.execution.succeeded both map to
    opencode.session_idle; both plugin and server dedupe on the
    mapped bus type so a completion emits exactly one event."""
    plugin = adapters._render_opencode_plugin()
    assert "const key = `${type}|${sessionId ?? \"\"}`" in plugin
    assert "dedupe_key: key" in plugin
    body = {"source": "opencode", "type": "opencode.session_idle",
            "session_id": "ses-1", "dedupe_key": "opencode.session_idle|ses-1",
            "payload": {"event_type": "session.idle"}}
    first = client.post("/events/ingest", json=body).json()
    second = client.post("/events/ingest", json={
        **body, "payload": {"event_type": "session.execution.succeeded"}}).json()
    assert first["deduped"] is False and second["deduped"] is True
    assert second["id"] == first["id"]
    # Even without dedupe_key (older plugin), server collapses.
    legacy = client.post("/events/ingest", json={
        "source": "opencode", "type": "opencode.session_idle",
        "session_id": "ses-2", "payload": {}}).json()
    assert legacy["deduped"] is False
    assert client.post("/events/ingest", json={
        "source": "opencode", "type": "opencode.session_idle",
        "session_id": "ses-2", "payload": {}}).json()["deduped"] is True
    assert len(client.get("/events", headers=AUTH).json()["events"]) == 2


def test_payload_empty_and_recent_notification_fallback(client):
    client.post("/events/ingest", json={
        "source": "workbuddy", "type": "workbuddy.notification",
        "session_id": "sess-42", "cwd": "D:/proj",
        "payload": {"message": "ready"}})
    resp = client.post("/events/ingest", json={
        "source": "workbuddy", "type": "workbuddy.task_stop",
        "session_id": None, "cwd": None, "payload_empty": True,
        "payload": {}})
    assert resp.status_code == 200
    event = client.get("/events", headers=AUTH).json()["events"][-1]
    assert event["payload_empty"] is True
    assert event["session_id"] == "sess-42"
    assert event["cwd"] == "D:/proj"
    assert event["context_fallback"] == "recent_notification"


def test_hook_script_logs_debug_and_flags_empty_payload(home_env):
    script = adapters._render_hook_script(
        "WorkBuddy", "workbuddy", "workbuddy.notification")
    assert "hook-debug.log" in script
    for token in ("raw_len", "parsed", "parse_error", "payload_empty",
                  "Write-HookDebug", "$rawLen = $raw.Length"):
        assert token in script
    assert "payload_empty = $payloadEmpty" in script
    assert "exit 0" in script
    assert "AsHashtable" not in script
    assert "Write-Host" not in script and "Write-Output" not in script


def test_events_query_and_wait(client):
    headers = _ingest_headers()
    client.post("/events/ingest", headers=headers, json={
        "source": "trae-cn", "type": "trae.task_stop",
        "session_id": "s1", "cwd": "D:/proj", "payload": {}})

    stranger = TestClient(create_app(),
                          client=("100.99.9.9", 50000))
    assert stranger.get("/events").status_code in (401, 403)
    resp = client.get("/events", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["latest_id"] == 1
    assert resp.json()["events"][0]["type"] == "trae.task_stop"

    # since=0 waits for the *next* event: times out empty here.
    resp = client.get("/events/wait?timeout=0.2", headers=AUTH)
    assert resp.json()["timed_out"] is True

    def later():
        time.sleep(0.3)
        client.post("/events/ingest", headers=headers, json={
            "source": "trae-cn", "type": "trae.notification",
            "payload": {"notification_type": "task_completed"}})

    threading.Thread(target=later).start()
    resp = client.get(
        "/events/wait?since=1&type=trae.notification&timeout=5",
        headers=AUTH)
    body = resp.json()
    assert body["timed_out"] is False
    assert body["events"][0]["payload"]["notification_type"] == \
        "task_completed"


def test_adapters_endpoint(client, monkeypatch, tmp_path):
    monkeypatch.setattr(adapters.Path, "home",
                        staticmethod(lambda: tmp_path))
    (tmp_path / ".trae-cn").mkdir()
    resp = client.get("/events/adapters", headers=AUTH)
    assert resp.status_code == 200
    trae = resp.json()["adapters"][0]
    assert trae["id"] == "trae-cn" and trae["detected"] is True
    assert trae["enabled"] is False

    resp = client.post("/events/adapters/trae-cn/enable", headers=AUTH)
    assert resp.status_code == 200 and resp.json()["enabled"] is True
    resp = client.post("/events/adapters/nope/enable", headers=AUTH)
    assert resp.status_code == 404


# -- Trae adapter install/uninstall -----------------------------------

@pytest.fixture()
def trae_env(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".trae-cn").mkdir(parents=True)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(adapters.Path, "home",
                        staticmethod(lambda: home))
    return home


def _read_hooks(home):
    return json.loads(
        (home / ".trae-cn" / "hooks.json").read_text(encoding="utf-8"))


def test_trae_install_creates_hooks(trae_env):
    assert adapters.trae_detect() is True
    assert adapters.trae_installed() is False
    result = adapters.trae_install()
    assert result["ok"] and result["backup"] is None
    assert adapters.trae_installed() is True

    data = _read_hooks(trae_env)
    assert set(data["hooks"]) == {"Stop", "Notification"}
    stop_cmd = data["hooks"]["Stop"][0]["hooks"][0]["command"]
    notif_cmd = data["hooks"]["Notification"][0]["hooks"][0]["command"]
    assert adapters.MARKER in stop_cmd
    assert "-EventType trae.task_stop" in stop_cmd
    assert "-EventType trae.notification" in notif_cmd

    script = settings.data_dir / "hooks" / \
        f"trae-cn-{adapters.MARKER}.ps1"
    text = script.read_text(encoding="utf-8")
    assert "/events/ingest" in text
    assert "X-FastMesh-Ingest-Token" not in text
    assert "exit 0" in text
    # Windows PowerShell 5.1 has no ConvertFrom-Json -AsHashtable
    # (that is PS7); using it silently empties the payload.
    assert "AsHashtable" not in text


def test_trae_install_preserves_user_hooks(trae_env):
    path = trae_env / ".trae-cn" / "hooks.json"
    user_hook = {"matcher": "Edit",
                 "hooks": [{"type": "command",
                            "command": "my-own-script.ps1",
                            "timeout": 5}]}
    path.write_text(json.dumps(
        {"version": 1, "hooks": {"PostToolUse": [user_hook],
                                 "Stop": [user_hook]}}),
        encoding="utf-8")

    result = adapters.trae_install()
    assert result["backup"]  # original backed up
    data = _read_hooks(trae_env)
    assert data["hooks"]["PostToolUse"] == [user_hook]
    assert data["hooks"]["Stop"][0] == user_hook
    assert len(data["hooks"]["Stop"]) == 2

    # Reinstall is idempotent: still exactly one of ours per event.
    adapters.trae_install()
    data = _read_hooks(trae_env)
    ours = [g for g in data["hooks"]["Stop"]
            if adapters.MARKER in g["hooks"][0]["command"]]
    assert len(ours) == 1

    # Uninstall removes only ours; the user's hooks stay.
    adapters.trae_uninstall()
    data = _read_hooks(trae_env)
    assert data["hooks"] == {"PostToolUse": [user_hook],
                             "Stop": [user_hook]}
    assert adapters.trae_installed() is False


def test_trae_uninstall_removes_created_file(trae_env):
    adapters.trae_install()
    adapters.trae_uninstall()
    assert not (trae_env / ".trae-cn" / "hooks.json").exists()


def test_trae_install_refuses_invalid_json(trae_env):
    path = trae_env / ".trae-cn" / "hooks.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        adapters.trae_install()
    assert path.read_text(encoding="utf-8") == "{broken"


# -- Claude Code / Codex / Cursor adapters ----------------------------

@pytest.fixture()
def home_env(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(adapters.Path, "home",
                        staticmethod(lambda: home))
    return home


def test_claude_install_merges_settings(home_env):
    (home_env / ".claude").mkdir()
    path = home_env / ".claude" / "settings.json"
    user_hook = {"matcher": "Bash",
                 "hooks": [{"type": "command", "command": "mine.sh"}]}
    path.write_text(json.dumps({
        "model": "opus", "permissions": {"allow": ["Bash(ls)"]},
        "hooks": {"PreToolUse": [user_hook]}}), encoding="utf-8")

    assert adapters.claude_detect() is True
    result = adapters.claude_install()
    assert result["backup"]
    assert adapters.claude_installed() is True
    data = json.loads(path.read_text(encoding="utf-8"))
    # User settings untouched, only our hooks added.
    assert data["model"] == "opus"
    assert data["permissions"] == {"allow": ["Bash(ls)"]}
    assert data["hooks"]["PreToolUse"] == [user_hook]
    stop = data["hooks"]["Stop"][0]["hooks"][0]
    assert stop["command"] == "powershell"  # exec form, no shell
    assert adapters.MARKER in " ".join(stop["args"])
    assert "claude.task_stop" in stop["args"]
    notif = data["hooks"]["Notification"][0]["hooks"][0]
    assert "claude.notification" in notif["args"]

    adapters.claude_install()  # idempotent
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["hooks"]["Stop"]) == 1

    adapters.claude_uninstall()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"model": "opus",
                    "permissions": {"allow": ["Bash(ls)"]},
                    "hooks": {"PreToolUse": [user_hook]}}
    assert adapters.claude_installed() is False


def test_claude_install_creates_and_removes_file(home_env):
    (home_env / ".claude").mkdir()
    adapters.claude_install()
    path = home_env / ".claude" / "settings.json"
    assert path.is_file()
    adapters.claude_uninstall()
    assert not path.exists()


def test_claude_install_refuses_invalid_json(home_env):
    (home_env / ".claude").mkdir()
    path = home_env / ".claude" / "settings.json"
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        adapters.claude_install()
    assert path.read_text(encoding="utf-8") == "{broken"


def test_codex_install_and_uninstall_preserves_config(home_env):
    (home_env / ".codex").mkdir()
    path = home_env / ".codex" / "config.toml"
    original = ('model = "gpt-5"\n\n[tui]\nnotifications = true\n')
    path.write_text(original, encoding="utf-8")

    assert adapters.codex_detect() is True
    assert adapters.codex_conflict() is False
    adapters.codex_install()
    assert adapters.codex_installed() is True
    text = path.read_text(encoding="utf-8")
    assert adapters.MARKER in text
    assert 'model = "gpt-5"' in text and "[tui]" in text
    import tomllib
    notify = tomllib.loads(text)["notify"]
    assert notify[0] == "powershell" and "-File" in notify

    adapters.codex_install()  # idempotent, still one notify
    text = path.read_text(encoding="utf-8")
    assert text.count("notify = [") == 1

    adapters.codex_uninstall()
    assert path.read_text(encoding="utf-8") == original
    assert adapters.codex_installed() is False


def test_codex_foreign_notify_is_chained_not_conflict(home_env):
    # Codex desktop itself occupies notify (computer-use); our
    # forwarder chains it instead of reporting a conflict.
    (home_env / ".codex").mkdir()
    path = home_env / ".codex" / "config.toml"
    original = 'notify = ["my-notifier", "turn-ended"]\nmodel = "x"\n'
    path.write_text(original, encoding="utf-8")
    assert adapters.codex_conflict() is False
    assert adapters.codex_installed() is False
    adapters.codex_install()
    assert adapters.codex_installed() is True
    script = adapters._hook_script_path("codex").read_text(
        encoding="utf-8")
    assert "my-notifier" in script and "turn-ended" in script
    assert "@args" in script  # original gets the same JSON arg
    adapters.codex_install()  # idempotent, chain preserved
    script = adapters._hook_script_path("codex").read_text(
        encoding="utf-8")
    assert "my-notifier" in script
    adapters.codex_uninstall()
    assert adapters.codex_installed() is False
    import tomllib
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["notify"] == ["my-notifier", "turn-ended"]
    assert data["model"] == "x"


def test_codex_non_argv_notify_is_conflict(home_env):
    (home_env / ".codex").mkdir()
    path = home_env / ".codex" / "config.toml"
    original = 'notify = "just-a-string"\n'
    path.write_text(original, encoding="utf-8")
    assert adapters.codex_conflict() is True
    with pytest.raises(ValueError):
        adapters.codex_install()
    assert path.read_text(encoding="utf-8") == original
    adapters.codex_uninstall()
    assert path.read_text(encoding="utf-8") == original


def test_codex_multiline_notify_chained(home_env):
    (home_env / ".codex").mkdir()
    path = home_env / ".codex" / "config.toml"
    path.write_text('notify = [\n  "a",\n  "b",\n]\n', encoding="utf-8")
    assert adapters.codex_conflict() is False
    adapters.codex_install()
    assert adapters.codex_installed() is True
    adapters.codex_uninstall()
    import tomllib
    assert tomllib.loads(path.read_text(
        encoding="utf-8"))["notify"] == ["a", "b"]


def test_codex_notify_under_table_is_not_top_level(home_env):
    (home_env / ".codex").mkdir()
    path = home_env / ".codex" / "config.toml"
    path.write_text('[tui]\nnotify = ["x"]\n', encoding="utf-8")
    assert adapters.codex_conflict() is False
    adapters.codex_install()
    import tomllib
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assert data["tui"]["notify"] == ["x"]
    assert adapters.MARKER in " ".join(data["notify"])


def test_cursor_install_merges_hooks(home_env):
    (home_env / ".cursor").mkdir()
    path = home_env / ".cursor" / "hooks.json"
    user_entry = {"command": "./hooks/mine.sh"}
    path.write_text(json.dumps(
        {"version": 1, "hooks": {"afterFileEdit": [user_entry],
                                 "stop": [user_entry]}}),
        encoding="utf-8")

    assert adapters.cursor_detect() is True
    adapters.cursor_install()
    assert adapters.cursor_installed() is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["hooks"]["afterFileEdit"] == [user_entry]
    assert data["hooks"]["stop"][0] == user_entry
    ours = data["hooks"]["stop"][1]
    assert adapters.MARKER in ours["command"]
    assert "cursor.task_stop" in ours["command"]

    adapters.cursor_install()  # idempotent
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["hooks"]["stop"]) == 2

    adapters.cursor_uninstall()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"version": 1,
                    "hooks": {"afterFileEdit": [user_entry],
                              "stop": [user_entry]}}


def test_cursor_install_creates_and_removes_file(home_env):
    (home_env / ".cursor").mkdir()
    adapters.cursor_install()
    path = home_env / ".cursor" / "hooks.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 1 and set(data["hooks"]) == {"stop"}
    adapters.cursor_uninstall()
    assert not path.exists()


def test_hook_scripts_are_silent_and_ps51_safe(home_env):
    for d in (".claude", ".codex", ".cursor"):
        (home_env / d).mkdir()
    adapters.claude_install()
    adapters.codex_install()
    adapters.cursor_install()
    for adapter_id in ("claude-code", "codex", "cursor"):
        script = settings.data_dir / "hooks" / \
            f"{adapter_id}-{adapters.MARKER}.ps1"
        text = script.read_text(encoding="utf-8")
        assert "/events/ingest" in text
        assert "exit 0" in text
        assert "AsHashtable" not in text
    codex_script = (settings.data_dir / "hooks" /
                    f"codex-{adapters.MARKER}.ps1").read_text(
                        encoding="utf-8")
    # Codex passes JSON as the last argument, not stdin.
    assert "$args" in codex_script
    assert "ReadToEnd" not in codex_script


def test_list_adapters_reports_all(home_env):
    (home_env / ".codex").mkdir()
    (home_env / ".codex" / "config.toml").write_text(
        'notify = ["theirs"]\n', encoding="utf-8")
    listed = {a["id"]: a for a in adapters.list_adapters()}
    assert set(listed) == {"trae-cn", "claude-code", "codex", "cursor",
                           "workbuddy", "minimax", "opencode", "doubao"}
    assert listed["doubao"]["supported"] is False
    assert listed["workbuddy"]["supported"] is True
    assert listed["claude-code"]["detected"] is False
    assert listed["cursor"]["detected"] is False
    assert listed["codex"]["detected"] is True
    # Foreign argv notify is chained (0.11.0), not a conflict.
    assert listed["codex"]["conflict"] is False
    assert listed["codex"]["enabled"] is False
    assert "一起工作" in listed["codex"]["note"]


# -- WorkBuddy / MiniMax / OpenCode / 豆包 adapters --------------------

def test_workbuddy_install_merges_settings(home_env):
    (home_env / ".workbuddy").mkdir()
    path = home_env / ".workbuddy" / "settings.json"
    user_hook = {"matcher": "Edit",
                 "hooks": [{"type": "command",
                            "command": "my-own-script.ps1"}]}
    path.write_text(json.dumps(
        {"sandbox": {"enabled": True},
         "hooks": {"PostToolUse": [user_hook]}}), encoding="utf-8")
    assert adapters.workbuddy_detect() is True
    result = adapters.workbuddy_install()
    assert result["backup"]
    assert adapters.workbuddy_installed() is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["sandbox"] == {"enabled": True}
    assert data["hooks"]["PostToolUse"] == [user_hook]
    stop_cmd = data["hooks"]["Stop"][0]["hooks"][0]["command"]
    notif_cmd = data["hooks"]["Notification"][0]["hooks"][0]["command"]
    assert adapters.MARKER in stop_cmd
    assert "-EventType workbuddy.task_stop" in stop_cmd
    assert "-EventType workbuddy.notification" in notif_cmd
    # Idempotent reinstall, then uninstall removes only ours.
    adapters.workbuddy_install()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert len(data["hooks"]["Stop"]) == 1
    adapters.workbuddy_uninstall()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"sandbox": {"enabled": True},
                    "hooks": {"PostToolUse": [user_hook]}}
    assert adapters.workbuddy_installed() is False


def test_minimax_plugin_package(home_env):
    (home_env / ".minimax").mkdir()
    assert adapters.minimax_detect() is True
    assert adapters.minimax_installed() is False
    adapters.minimax_install()
    assert adapters.minimax_installed() is True
    plugin = adapters.minimax_plugin_dir()
    manifest = json.loads(
        (plugin / ".minimax-plugin" / "plugin.json").read_text(
            encoding="utf-8"))
    assert manifest["name"] == "fastmesh1211-listener"
    assert manifest["hooks"] == ["hooks/hooks.json"]
    assert (plugin / "icon.png").read_bytes().startswith(b"\x89PNG")
    hooks = json.loads((plugin / "hooks" / "hooks.json").read_text(
        encoding="utf-8"))["hooks"]
    assert set(hooks) == {"Stop", "PermissionRequest"}
    stop = hooks["Stop"][0]["hooks"][0]
    assert "-EventType minimax.task_stop" in stop["commandWindows"]
    assert adapters.MARKER in stop["commandWindows"]
    assert stop["timeout"] <= 10
    script = (plugin / "scripts" /
              f"{adapters.MARKER}.ps1").read_text(encoding="utf-8")
    assert "/events/ingest" in script and "exit 0" in script
    # Reinstall over our own package is fine; uninstall removes it.
    adapters.minimax_install()
    adapters.minimax_uninstall()
    assert not plugin.exists()
    assert adapters.minimax_installed() is False


def test_minimax_refuses_foreign_plugin_dir(home_env):
    plugin = adapters.minimax_plugin_dir()
    plugin.mkdir(parents=True)
    (plugin / "keep.txt").write_text("mine", encoding="utf-8")
    assert adapters.minimax_conflict() is True
    with pytest.raises(ValueError):
        adapters.minimax_install()
    with pytest.raises(ValueError):
        adapters.minimax_uninstall()
    assert (plugin / "keep.txt").read_text(encoding="utf-8") == "mine"


def test_opencode_plugin_file(home_env):
    (home_env / ".config" / "opencode").mkdir(parents=True)
    assert adapters.opencode_detect() is True
    adapters.opencode_install()
    assert adapters.opencode_installed() is True
    text = adapters.opencode_plugin_path().read_text(encoding="utf-8")
    assert "session.idle" in text and "opencode.session_idle" in text
    assert "session.error" in text and "opencode.session_error" in text
    assert "/events/ingest" in text
    adapters.opencode_uninstall()
    assert not adapters.opencode_plugin_path().exists()


def test_opencode_refuses_foreign_plugin_file(home_env):
    path = adapters.opencode_plugin_path()
    path.parent.mkdir(parents=True)
    path.write_text("// mine", encoding="utf-8")
    assert adapters.opencode_conflict() is True
    with pytest.raises(ValueError):
        adapters.opencode_install()
    assert path.read_text(encoding="utf-8") == "// mine"


def test_doubao_detected_but_unsupported(home_env):
    (home_env / "Doubao").mkdir()
    assert adapters.doubao_detect() is True
    assert adapters.doubao_installed() is False
    with pytest.raises(ValueError):
        adapters.doubao_install()
    assert adapters.doubao_uninstall() == {"ok": True, "removed": False}
    listed = {a["id"]: a for a in adapters.list_adapters()}
    assert listed["doubao"]["detected"] is True
    assert listed["doubao"]["supported"] is False
    assert listed["doubao"]["enabled"] is False

import json
import os
import tempfile
from pathlib import Path

# Configure an isolated instance before importing the package.
_tmp = Path(tempfile.mkdtemp(prefix="fastmesh1211-test-"))
os.environ["FASTMESH1211_CONFIG"] = str(_tmp / "config.json")
os.environ["FASTMESH1211_DATA_DIR"] = str(_tmp / "data")
os.environ["FASTMESH1211_ALLOWED_IPS"] = "127.0.0.1"
# Legacy tests predate admission; audit mirrors existing installs.
# P0 tests flip settings.admission_mode to strict explicitly.
os.environ["FASTMESH1211_ADMISSION_MODE"] = "audit"

# Device-binding identity for the default test client: agent
# "unit-test" bound to 127.0.0.1 (TestClient source). Tests use
# client=("127.0.0.1", 50000); unknown-device tests use other IPs.
_data = _tmp / "data"
_data.mkdir(parents=True, exist_ok=True)
(_data / "agents.json").write_text(json.dumps({
    "agents": {"unit-test": {
        "agent_id": "unit-test", "display_name": "单元测试",
        "tier": "operate", "color": "#2563eb", "enabled": True,
        "created_at": 0}},
    "audit": [],
    "device_bindings": {"127.0.0.1": {
        "agent_id": "unit-test", "device_name": "test",
        "bound_at": 0}},
    "device_rejected": {},
}), encoding="utf-8")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_confirmations():
    # Pending L3 confirmations now surface on the bubble (0.10.49);
    # they must not leak between tests.
    from fastmesh1211.intent import confirmations
    with confirmations._lock:
        confirmations._ensure_loaded()
        confirmations._items.clear()
        confirmations._save_locked()
    yield
    with confirmations._lock:
        confirmations._items.clear()
        confirmations._save_locked()


@pytest.fixture(autouse=True)
def _reset_gui_lease():
    # The GUI lease is process-wide and idle-releases after 5 min;
    # tests must not inherit a previous test's holder.
    from fastmesh1211.agents import gui_lease
    gui_lease.reset()
    yield
    gui_lease.reset()

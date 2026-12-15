import os
import tempfile
from pathlib import Path

# Configure an isolated instance before importing the package.
_tmp = Path(tempfile.mkdtemp(prefix="fastmesh1211-test-"))
os.environ["FASTMESH1211_CONFIG"] = str(_tmp / "config.json")
os.environ["FASTMESH1211_DATA_DIR"] = str(_tmp / "data")
os.environ["FASTMESH1211_TOKEN"] = "unit-test-token"
os.environ["FASTMESH1211_ALLOWED_IPS"] = "127.0.0.1,testclient"
# Legacy tests predate admission; audit mirrors existing installs.
# P0 tests flip settings.admission_mode to strict explicitly.
os.environ["FASTMESH1211_ADMISSION_MODE"] = "audit"


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_gui_lease():
    # The GUI lease is process-wide and idle-releases after 5 min;
    # tests must not inherit a previous test's holder.
    from fastmesh1211.agents import gui_lease
    gui_lease.reset()
    yield
    gui_lease.reset()

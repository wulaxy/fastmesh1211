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

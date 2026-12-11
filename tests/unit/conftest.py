import os
import tempfile
from pathlib import Path

# Configure an isolated instance before importing the package.
_tmp = Path(tempfile.mkdtemp(prefix="muse-agent-test-"))
os.environ["MUSE_AGENT_CONFIG"] = str(_tmp / "config.json")
os.environ["MUSE_AGENT_DATA_DIR"] = str(_tmp / "data")
os.environ["MUSE_AGENT_TOKEN"] = "unit-test-token"
os.environ["MUSE_AGENT_ALLOWED_IPS"] = "127.0.0.1,testclient"

"""Generate docs/openapi.json offline (runtime docs endpoints stay off)."""
import json
import os
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="muse-agent-openapi-"))
os.environ.setdefault("MUSE_AGENT_CONFIG", str(_tmp / "config.json"))
os.environ.setdefault("MUSE_AGENT_DATA_DIR", str(_tmp / "data"))
os.environ.setdefault("MUSE_AGENT_TOKEN", "openapi-generation-only")

from muse_agent.app import create_app  # noqa: E402

out = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(create_app().openapi(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(out)

"""Generate docs/openapi.json offline (runtime docs endpoints stay off)."""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_tmp = Path(tempfile.mkdtemp(prefix="fastmesh1211-openapi-"))
os.environ.setdefault("FASTMESH1211_CONFIG", str(_tmp / "config.json"))
os.environ.setdefault("FASTMESH1211_DATA_DIR", str(_tmp / "data"))
os.environ.setdefault("FASTMESH1211_TOKEN", "openapi-generation-only")

from fastmesh1211.app import create_app  # noqa: E402

out = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(create_app().openapi(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(out)

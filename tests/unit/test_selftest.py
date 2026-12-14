"""Smoke-test mode tests: the checks that catch a broken exe bundle."""
from __future__ import annotations

import json
from pathlib import Path

from fastmesh1211 import control, selftest


def test_parse_mode_selftest():
    assert control.parse_mode(["--selftest"]) == "selftest"
    assert control.parse_mode(["--selftest", "out.json"]) == "selftest"
    # Selftest wins over service: it must never start the service.
    assert control.parse_mode(["--service", "--selftest"]) == "selftest"


def test_selftest_report_shape():
    report = selftest.run_selftest()
    assert report["version"]
    assert set(report["checks"]) == {
        "pil", "overlay", "mss", "webview", "uia", "service", "events",
        "update", "roundtrip", "icon"}
    for result in report["checks"].values():
        assert isinstance(result["ok"], bool)
        assert result["detail"]
    assert report["ok"] == all(
        r["ok"] for r in report["checks"].values())


def test_selftest_pil_actually_encodes():
    # The 0.10.15 bug: PIL present in name, codecs missing in bundle.
    assert "encode ok" in selftest._check_pil()


def test_selftest_main_writes_json(tmp_path: Path):
    out = tmp_path / "selftest.json"
    code = selftest.main(["--selftest", str(out)])
    report = json.loads(out.read_text(encoding="utf-8"))
    assert code == (0 if report["ok"] else 1)

"""Update-check tests: version compare, asset trust rules, digest
verification, skip + throttle.  Network is always mocked."""
from __future__ import annotations

import hashlib
import io
import json

import pytest

from fastmesh1211 import update

INSTALLER = b"fake-installer-bytes" * 100
DIGEST = hashlib.sha256(INSTALLER).hexdigest()


def release_payload(version="0.10.27", *, digest=DIGEST, url=None,
                    name=None, body="## 更新\n- 修了 **一个** 问题\n"
                    "- [详情](https://example.com)"):
    return {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "body": body,
        "assets": [{
            "name": name or f"FastMesh-{version}-setup.exe",
            "browser_download_url": url or (
                "https://github.com/wulaxy/fastmesh1211/releases/"
                f"download/v{version}/FastMesh-{version}-setup.exe"),
            "digest": f"sha256:{digest}" if digest else None,
            "size": len(INSTALLER),
        }],
    }


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def json_opener(payload, calls=None):
    def opener(request, timeout=None):
        if calls is not None:
            calls.append(request.full_url)
        return FakeResponse(json.dumps(payload).encode())
    return opener


def test_parse_version():
    assert update.parse_version("v0.10.26") == (0, 10, 26)
    assert update.parse_version("0.10.26") == (0, 10, 26)
    assert update.parse_version("0.10") is None
    assert update.parse_version("v0.10.26-beta") is None
    assert update.parse_version("") is None


def test_notes_excerpt_strips_markdown_and_truncates():
    text = update.notes_excerpt(
        "# 标题\n- 修了 **问题** 和 `代码`\n![图](x.png)\n"
        "[链接](https://example.com)\n| 表 | 格 |")
    assert text == "标题 修了 问题 和 代码 链接"
    long = update.notes_excerpt("字" * 500)
    assert len(long) == update.NOTES_MAX_CHARS + 1
    assert long.endswith("…")


def test_select_asset_trust_rules():
    good = release_payload()
    asset = update.select_asset(good, "0.10.27")
    assert asset["sha256"] == DIGEST
    # Foreign download host, wrong name, missing digest: all refused.
    assert update.select_asset(
        release_payload(url="https://evil.example/x.exe"),
        "0.10.27") is None
    assert update.select_asset(
        release_payload(name="FastMesh-0.10.27.zip"), "0.10.27") is None
    assert update.select_asset(
        release_payload(digest=None), "0.10.27") is None
    assert update.select_asset(
        release_payload(digest="not-a-hash"), "0.10.27") is None


def test_check_update_available_and_throttle(tmp_path):
    calls = []
    opener = json_opener(release_payload(), calls)
    r = update.check("0.10.26", tmp_path, now=1000.0, opener=opener)
    assert r["ok"] and r["update_available"] and not r["skipped"]
    assert r["latest"] == "0.10.27"
    assert "修了 一个 问题" in r["notes"]
    # Within 6h: served from cache, no second network call.
    r2 = update.check("0.10.26", tmp_path, now=2000.0, opener=opener)
    assert r2["from_cache"] and len(calls) == 1
    # Forced (manual) always re-checks.
    update.check("0.10.26", tmp_path, force=True, now=2000.0,
                 opener=opener)
    assert len(calls) == 2
    # After the throttle window it re-checks on its own.
    update.check("0.10.26", tmp_path,
                 now=2000.0 + update.CHECK_THROTTLE_SECONDS + 1,
                 opener=opener)
    assert len(calls) == 3


def test_check_newer_local_is_up_to_date(tmp_path):
    # PC runs 0.10.26 while the latest release is 0.10.24.
    opener = json_opener(release_payload("0.10.24"))
    r = update.check("0.10.26", tmp_path, now=1000.0, opener=opener)
    assert r["ok"] and not r["update_available"]
    assert r["latest"] == "0.10.24"


def test_check_skip_persists(tmp_path):
    opener = json_opener(release_payload())
    update.check("0.10.26", tmp_path, now=1000.0, opener=opener)
    update.skip(tmp_path, "0.10.27")
    r = update.check("0.10.26", tmp_path, now=2000.0, opener=opener)
    assert r["update_available"] and r["skipped"]
    # A still-newer release is not covered by the old skip.
    opener2 = json_opener(release_payload("0.10.28"))
    r2 = update.check("0.10.26", tmp_path, force=True, now=3000.0,
                      opener=opener2)
    assert r2["latest"] == "0.10.28" and not r2["skipped"]


def test_check_failure_keeps_cache_and_retries(tmp_path):
    opener = json_opener(release_payload())
    update.check("0.10.26", tmp_path, now=1000.0, opener=opener)

    def boom(request, timeout=None):
        raise OSError("network down")

    r = update.check("0.10.26", tmp_path, force=True, now=2000.0,
                     opener=boom)
    assert not r["ok"] and "network down" in r["error"]
    assert r["latest"] == "0.10.27" and r["update_available"]
    # Failure did not refresh the throttle: next auto check retries.
    calls = []
    update.check("0.10.26", tmp_path,
                 now=1000.0 + update.CHECK_THROTTLE_SECONDS + 1,
                 opener=json_opener(release_payload(), calls))
    assert len(calls) == 1


def test_check_rejects_unverifiable_new_release(tmp_path):
    opener = json_opener(release_payload(digest=None))
    r = update.check("0.10.26", tmp_path, now=1000.0, opener=opener)
    assert not r["ok"] and "SHA-256" in r["error"]


def test_check_ignores_draft_and_prerelease(tmp_path):
    for flag in ("draft", "prerelease"):
        payload = release_payload()
        payload[flag] = True
        r = update.check("0.10.26", tmp_path, force=True, now=1000.0,
                         opener=json_opener(payload))
        assert not r["ok"]


def _seed_state(tmp_path, **asset_overrides):
    asset = {"name": "FastMesh-0.10.27-setup.exe",
             "url": ("https://github.com/wulaxy/fastmesh1211/releases/"
                     "download/v0.10.27/FastMesh-0.10.27-setup.exe"),
             "sha256": DIGEST, "size": len(INSTALLER)}
    asset.update(asset_overrides)
    update.save_state(tmp_path, {
        "last_check": 1000.0, "latest_version": "0.10.27",
        "notes": "", "asset": asset, "skipped_version": ""})


def test_download_verifies_digest(tmp_path):
    _seed_state(tmp_path)
    seen = []
    path = update.download_installer(
        tmp_path, tmp_path / "dl",
        opener=lambda req, timeout=None: FakeResponse(INSTALLER),
        progress=lambda done, total: seen.append((done, total)))
    assert path.read_bytes() == INSTALLER
    assert seen and seen[-1] == (len(INSTALLER), len(INSTALLER))


def test_download_mismatch_deletes_file(tmp_path):
    _seed_state(tmp_path)
    with pytest.raises(ValueError, match="SHA-256"):
        update.download_installer(
            tmp_path, tmp_path / "dl",
            opener=lambda req, timeout=None: FakeResponse(b"tampered"))
    assert list((tmp_path / "dl").iterdir()) == []


def test_download_refuses_tampered_state(tmp_path):
    _seed_state(tmp_path, url="https://evil.example/x.exe")
    with pytest.raises(ValueError):
        update.download_installer(
            tmp_path, tmp_path / "dl",
            opener=lambda req, timeout=None: FakeResponse(INSTALLER))
    _seed_state(tmp_path, sha256="")
    with pytest.raises(ValueError):
        update.download_installer(
            tmp_path, tmp_path / "dl",
            opener=lambda req, timeout=None: FakeResponse(INSTALLER))


def test_panel_js_escapes_intact():
    # The panel HTML lives in an r-string; a literal newline inside
    # a JS string/regex kills the whole panel script silently.
    from fastmesh1211.desktop import PANEL_HTML

    assert r"s.allowed_ips.join('\n')" in PANEL_HTML
    assert r"t.split(/\r?\n/)" in PANEL_HTML
    assert "upd-banner" in PANEL_HTML
    assert 'class="card"' not in PANEL_HTML

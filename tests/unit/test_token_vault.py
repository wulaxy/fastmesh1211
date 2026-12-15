"""0.10.41 token copy/reset separation.

Copy reads a DPAPI-sealed recoverable copy (panel-only); reset
kills the old token immediately. Auth still compares hashes.
Off-Windows DPAPI is unavailable, so store logic is tested with
a reversible fake seal; the real DPAPI path is verified on the
owner PC with a dummy agent.
"""
import base64
import json
import sys

import pytest

from fastmesh1211 import token_vault
from fastmesh1211.agents import AgentStore


@pytest.fixture()
def fake_vault(monkeypatch):
    def seal(plain):
        return "dpapi1:" + base64.b64encode(
            plain.encode()[::-1]).decode()

    def unseal(sealed):
        if not sealed or not sealed.startswith("dpapi1:"):
            return None
        return base64.b64decode(sealed[7:])[::-1].decode()

    monkeypatch.setattr(token_vault, "seal", seal)
    monkeypatch.setattr(token_vault, "unseal", unseal)
    monkeypatch.setattr(token_vault, "available", lambda: True)
    return seal, unseal


def test_vault_unavailable_off_windows():
    if sys.platform == "win32":
        pytest.skip("DPAPI present on Windows")
    assert token_vault.available() is False
    assert token_vault.seal("secret") is None
    assert token_vault.unseal("dpapi1:AAAA") is None
    assert token_vault.unseal(None) is None
    assert token_vault.unseal("garbage") is None


def test_copy_current_after_issue(fake_vault, tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("dummy", "测试", "operate")
    _meta, token = store.issue_token("dummy")
    assert store.reveal_token("dummy") == token
    # Plaintext never at rest; sealed blob never in public view.
    raw = (tmp_path / "agents.json").read_text(encoding="utf-8")
    assert token not in raw
    public = json.dumps(store.list_agents())
    assert "vault" not in public and "hash" not in public
    assert store.list_agents()[0]["tokens"][0]["copyable"] is True


def test_pre_sealing_token_needs_reset_once(tmp_path):
    # No fake vault: issue is hash-only, like pre-0.10.41 rows.
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("dummy", "测试", "operate")
    _meta, token = store.issue_token("dummy")
    if sys.platform != "win32":
        assert store.reveal_token("dummy") is None
        assert store.list_agents()[0]["tokens"][0][
            "copyable"] is False
    assert store.authenticate(token).agent_id == "dummy"


def test_reset_kills_old_and_copy_works(fake_vault, tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("dummy", "测试", "operate")
    _m, old = store.issue_token("dummy")
    _m, extra = store.issue_token("dummy")
    _meta, new = store.rotate_token("dummy")
    assert store.authenticate(old) is None
    assert store.authenticate(extra) is None
    assert store.authenticate(new).agent_id == "dummy"
    assert store.reveal_token("dummy") == new


def test_revoke_clears_sealed_copy(fake_vault, tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.create_agent("dummy", "测试", "operate")
    _m, token = store.issue_token("dummy")
    store.revoke_agent("dummy")
    assert store.reveal_token("dummy") is None
    assert store.authenticate(token) is None
    raw = (tmp_path / "agents.json").read_text(encoding="utf-8")
    assert "dpapi1:" not in raw


def test_legacy_seal_reset_revoke(fake_vault, tmp_path):
    store = AgentStore(data_dir=tmp_path)
    store.set_legacy_hash("shared-old")
    assert store.reveal_legacy_token() is None  # hash-only era
    assert store.legacy_status()["copyable"] is False
    assert store.seal_legacy("shared-old") is True
    assert store.reveal_legacy_token() == "shared-old"
    assert store.legacy_status()["copyable"] is True
    new = store.reset_legacy_token()
    assert store.authenticate("shared-old") is None
    assert store.authenticate(new).agent_id == "legacy"
    assert store.reveal_legacy_token() == new
    store.revoke_legacy()
    assert store.reveal_legacy_token() is None
    assert store.authenticate(new) is None


def test_no_http_route_returns_token():
    """Panel-only reveal: no router module may reference the
    reveal/seal helpers or token_once."""
    import pathlib

    src = pathlib.Path(__file__).resolve().parents[2] / "src" \
        / "fastmesh1211"
    for path in src.glob("*.py"):
        if path.name in ("agents.py", "desktop.py",
                         "token_vault.py"):
            continue
        text = path.read_text(encoding="utf-8")
        assert "reveal_token" not in text, path.name
        assert "reveal_legacy" not in text, path.name
        assert "token_once" not in text, path.name

"""0.11.10: timeline agent/kind filters combined with status;
SSH public key import in detail settings, panel-bridge only."""
import base64
import struct

from fastmesh1211.desktop import PANEL_HTML, PanelApi


def _pubkey():
    blob = struct.pack(">I", 11) + b"ssh-ed25519"
    blob += struct.pack(">I", 32) + bytes(range(32))
    return "ssh-ed25519 " + base64.b64encode(blob).decode()


def test_timeline_agent_kind_filters_in_panel():
    for needle in ('id="tl-agent"', 'id="tl-kind"',
                   "全部 Agent", "全部类型", "操作类型",
                   "tlAgentOf", "tlKindOf", "setTlAgent",
                   "setTlKind", "没有符合筛选的记录"):
        assert needle in PANEL_HTML, needle
    # Combined with the existing status filter.
    assert "tlFilter==='failed'" in PANEL_HTML
    assert "tlAgent!=='all'" in PANEL_HTML
    assert "tlKind!=='all'" in PANEL_HTML


def test_ssh_key_ui_in_detail_settings():
    for needle in ("SSH 公钥", "导入公钥", "askImportSshKey",
                   "askRemoveSshKey", "不要私钥"):
        assert needle in PANEL_HTML, needle


def test_ssh_key_bridge_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("FASTMESH_SSH_AUTHORIZED_KEYS",
                       str(tmp_path / "authorized_keys"))
    from fastmesh1211 import desktop
    monkeypatch.setattr(desktop.settings, "data_dir", tmp_path)
    api = PanelApi(None)
    bad = api.import_ssh_key("agent-a", "not a key")
    assert bad["ok"] is False
    out = api.import_ssh_key("agent-a", _pubkey())
    assert out["ok"] is True, out
    fp = out["key"]["fingerprint"]
    assert fp.startswith("SHA256:")
    again = api.import_ssh_key("agent-a", _pubkey())
    assert again["ok"] is False  # duplicate
    removed = api.remove_ssh_key("agent-a", fp)
    assert removed["ok"] is True, removed
    assert api.remove_ssh_key("agent-a", fp)["ok"] is False


def test_no_http_route_for_ssh_keys():
    from fastmesh1211.app import app
    paths = [getattr(r, "path", "") for r in app.routes]
    assert not any("ssh" in p for p in paths), paths

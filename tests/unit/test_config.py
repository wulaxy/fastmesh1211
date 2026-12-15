import json

from fastmesh1211.config import load_settings


def test_safe_defaults(tmp_path):
    settings = load_settings(tmp_path / "missing.json", environ={})
    assert settings.host == "127.0.0.1"
    assert settings.port == 8001
    assert settings.allowed_ips == set()
    assert not hasattr(settings, "token")


def test_old_config_keys_ignored_and_env_override(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({
        "host": "100.64.0.1", "port": 9000,
        "token": "old-removed-key", "token_file": "x",
        "legacy_token_mode": "revoked",
        "allowed_ips": ["100.64.0.2"],
    }), encoding="utf-8")
    settings = load_settings(cfg, environ={"FASTMESH1211_PORT": "9100"})
    assert settings.host == "100.64.0.1"
    assert settings.port == 9100
    assert settings.allowed_ips == {"100.64.0.2"}
    assert settings.data_dir == tmp_path
    # No credential file is generated on first run.
    assert not (tmp_path / "token.txt").exists()


def test_legacy_env_prefix_still_accepted(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    settings = load_settings(cfg, environ={"MUSE_AGENT_PORT": "9200"})
    assert settings.port == 9200
    # New prefix wins over the legacy one.
    settings = load_settings(
        cfg,
        environ={"MUSE_AGENT_PORT": "9200", "FASTMESH1211_PORT": "9300"},
    )
    assert settings.port == 9300

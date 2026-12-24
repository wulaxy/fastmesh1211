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
    assert settings.data_dir == tmp_path / "data"
    assert settings.exchange_dir == tmp_path / "exchange"
    assert settings.log_dir == tmp_path / "data" / "logs"
    # No credential file is generated on first run.
    assert not (tmp_path / "token.txt").exists()



def test_legacy_install_root_migrates_into_data(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({
        "host": "127.0.0.1", "data_dir": str(tmp_path),
        "log_dir": str(tmp_path / "logs"),
    }), encoding="utf-8")
    (tmp_path / "agents.json").write_text("{}", encoding="utf-8")
    (tmp_path / "protocol.json").write_text("{}", encoding="utf-8")
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "agent.log").write_text("x", encoding="utf-8")
    (tmp_path / "exchange").mkdir()
    settings = load_settings(cfg, environ={})
    assert settings.data_dir == tmp_path / "data"
    assert settings.exchange_dir == tmp_path / "exchange"
    settings.ensure_dirs()
    assert (tmp_path / "data" / "agents.json").is_file()
    assert (tmp_path / "data" / "protocol.json").is_file()
    assert (tmp_path / "data" / "logs" / "agent.log").is_file()
    assert (tmp_path / "data" / "config.json").is_file()
    assert not (tmp_path / "config.json").exists()
    assert not (tmp_path / "agents.json").exists()
    raw = json.loads((tmp_path / "data" / "config.json").read_text())
    assert raw["data_dir"] == str(tmp_path / "data")
    assert raw["exchange_dir"] == str(tmp_path / "exchange")
    # Second load from the new location is stable.
    again = load_settings(tmp_path / "data" / "config.json", environ={})
    assert again.data_dir == tmp_path / "data"
    assert again.exchange_dir == tmp_path / "exchange"


def test_asyncio_log_hygiene_filters_connection_reset():
    import logging
    from fastmesh1211 import core
    aio = logging.getLogger("asyncio")
    assert aio.propagate is False
    assert core.logger.handlers[0] in aio.handlers
    filters = [f for f in aio.filters
               if isinstance(f, core._ConnectionResetFilter)]
    assert filters
    assert not filters[0].filter(logging.LogRecord(
        "asyncio", logging.ERROR, "", 0,
        "Exception in callback: ConnectionResetError: [WinError 10054]",
        (), None))
    assert filters[0].filter(logging.LogRecord(
        "asyncio", logging.WARNING, "", 0, "Executing <Task ...>",
        (), None))

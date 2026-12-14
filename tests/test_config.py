import os
import stat

from mediasweep.core.config import Config


def test_config_round_trip_and_private_permissions():
    cfg = Config.load()
    assert cfg.tmdb_api_key == ""
    cfg.tmdb_api_key = "not-a-real-key"
    cfg.scan_roots = ["drive:ABCD-1234", "/home/tester/Pictures"]
    cfg.save()
    mode = stat.S_IMODE(os.stat(Config.path()).st_mode)
    assert mode == 0o600
    again = Config.load()
    assert again.tmdb_api_key == "not-a-real-key"
    assert again.scan_roots == ["drive:ABCD-1234", "/home/tester/Pictures"]


def test_env_key_used_when_config_has_none(monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "from-env")
    cfg = Config.load()
    assert cfg.tmdb_key() == "from-env"
    cfg.save()
    assert "from-env" not in Config.path().read_text()  # never copied into the config file


def test_unknown_keys_ignored():
    p = Config.path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('event_gap_hours = 3.0\nsomething_old = 1\n')
    assert Config.load().event_gap_hours == 3.0

from __future__ import annotations

from pathlib import Path

import pytest

from db.backends import DictRow, SqliteConnectionWrapper, is_turso_configured, turso_credentials_from_config
from db.models import Database, get_db, load_config


def test_remote_execute_accepts_list_params():
    seen: list[Any] = []

    class _Inner:
        def execute(self, sql, params):
            seen.append(params)
            return self

        def fetchone(self):
            return None

    wrapper = SqliteConnectionWrapper(_Inner(), is_remote=True)
    wrapper.execute("SELECT ?", [1])
    assert seen == [(1,)]


def test_dict_row_get():
    row = DictRow(["graduated_spot", "is_spot_only"], [1, 0])
    assert row.get("graduated_spot") == 1
    assert row.get("missing", 0) == 0


def test_turso_not_configured_without_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("TURSO_DATABASE_URL", raising=False)
    monkeypatch.delenv("TURSO_AUTH_TOKEN", raising=False)
    cfg = load_config()
    url, token = turso_credentials_from_config(cfg)
    assert not is_turso_configured(url, token)
    db = get_db({**cfg, "database": {**cfg["database"], "path": str(tmp_path / "t.db")}})
    assert not db.uses_turso
    with db.connect() as conn:
        conn.execute("SELECT 1")


def test_env_overrides_turso_and_proxy(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TURSO_DATABASE_URL", "libsql://test-example.turso.io")
    monkeypatch.setenv("TURSO_AUTH_TOKEN", "token")
    monkeypatch.setenv("ALPHA_PROXY_ENABLED", "false")
    monkeypatch.setenv("ALPHA_SERVERLESS", "true")
    cfg = load_config()
    assert cfg["database"]["turso_url"] == "libsql://test-example.turso.io"
    assert cfg["proxy"]["enabled"] is False
    assert cfg["runtime"]["serverless"] is True


def test_alpha_smtp_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ALPHA_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("ALPHA_SMTP_USER", "u@example.com")
    monkeypatch.setenv("ALPHA_SMTP_PASSWORD", "secret")
    monkeypatch.setenv("ALPHA_SMTP_TO", "a@x.com,b@x.com")
    cfg = load_config()
    email = cfg["alerts"]["email"]
    assert email["smtp_host"] == "smtp.example.com"
    assert email["username"] == "u@example.com"
    assert email["password"] == "secret"
    assert email["to_addrs"] == ["a@x.com", "b@x.com"]


def test_check_only_health_serverless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from collector.alerts import check_collector_health

    monkeypatch.delenv("TURSO_DATABASE_URL", raising=False)
    monkeypatch.delenv("TURSO_AUTH_TOKEN", raising=False)
    db_path = tmp_path / "health.db"
    cfg = load_config()
    cfg = {**cfg, "database": {**cfg["database"], "path": str(db_path)}}
    get_db(cfg)
    monkeypatch.setattr("collector.alerts.load_config", lambda _p=None: cfg)
    reasons = check_collector_health(serverless=True)
    assert any("从未记录" in r for r in reasons)
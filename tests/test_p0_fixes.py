from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from collector.fetch_snapshots import apply_funding_fallback
from db.models import _deep_merge, _apply_config_env_overrides, load_config
from db.util_math import pct_change


def test_pct_change_positive():
    assert pct_change(100.0, 110.0) == pytest.approx(10.0)


def test_pct_change_negative_old_uses_abs_denominator():
    assert pct_change(-100.0, -80.0) == pytest.approx(20.0)


def test_pct_change_zero_old_returns_none():
    assert pct_change(0.0, 50.0) is None


def test_apply_funding_fallback_carries_previous():
    prev = {"funding_rate": -0.01, "funding_interval_hours": 4}
    snap = {"has_futures": 1, "funding_rate": None}
    merged = apply_funding_fallback(snap, prev)
    assert merged["funding_rate"] == -0.01
    assert merged["funding_interval_hours"] == 4


def test_deep_merge_nested():
    base = {"alerts": {"enabled": True, "email": {"host": "smtp.example.com"}}}
    override = {"alerts": {"email": {"password": "secret"}}}
    merged = _deep_merge(base, override)
    assert merged["alerts"]["enabled"] is True
    assert merged["alerts"]["email"]["host"] == "smtp.example.com"
    assert merged["alerts"]["email"]["password"] == "secret"


def test_env_smtp_password_override(monkeypatch):
    monkeypatch.setenv("ALERTS_SMTP_PASSWORD", "from-env")
    cfg = _apply_config_env_overrides({"alerts": {"email": {"password": ""}}})
    assert cfg["alerts"]["email"]["password"] == "from-env"


def test_load_config_merges_local(tmp_path, monkeypatch):
    root = tmp_path
    main_cfg = root / "config.yaml"
    local_cfg = root / "config.local.yaml"
    main_cfg.write_text(yaml.dump({"proxy": {"enabled": True, "http": "http://127.0.0.1:7890"}}))
    local_cfg.write_text(yaml.dump({"alerts": {"enabled": False}}))
    monkeypatch.delenv("ALERTS_SMTP_PASSWORD", raising=False)
    cfg = load_config(main_cfg)
    assert cfg["proxy"]["http"] == "http://127.0.0.1:7890"
    assert cfg["alerts"]["enabled"] is False


def test_spot_universe_imports_announcement_helpers():
    from collector import spot_universe

    assert callable(spot_universe.fetch_and_cache_announcements)
    assert callable(spot_universe.search_cached_announcements)


def test_snapshot_value_reads_row():
    from scorer.futures_probability import snapshot_value

    row = {"volume_24h": "123.5", "price": None}
    assert snapshot_value(row, "volume_24h") == pytest.approx(123.5)
    assert snapshot_value(row, "price") is None
    assert snapshot_value(None, "volume_24h") is None

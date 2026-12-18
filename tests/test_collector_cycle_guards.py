from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from collector.alerts import (
    META_ABORT_AT,
    META_ABORT_COUNT,
    META_ABORT_ERRORS,
    META_ABORT_REASON,
    META_SUCCESS,
    check_collector_health,
    record_collector_abort,
)
from collector.client import BinanceClient
from collector.fetch_snapshots import evaluate_cycle_abort, fetch_snapshots
from db.backends import reset_thread_connection_state
from db.models import Database, get_db


@pytest.fixture(autouse=True)
def _reset_db_thread_state():
    reset_thread_connection_state()
    yield
    reset_thread_connection_state()


def _abort_kwargs(**overrides: Any) -> dict[str, Any]:
    base = {
        "now_monotonic": 0.0,
        "deadline": 100.0,
        "consecutive_failures": 0,
        "abort_consecutive": 20,
        "count": 0,
        "errors": 0,
        "abort_min_attempts": 30,
        "abort_error_rate": 0.6,
    }
    base.update(overrides)
    return base


def test_evaluate_cycle_abort_timeout():
    assert (
        evaluate_cycle_abort(**_abort_kwargs(now_monotonic=100.0, deadline=100.0))
        == "cycle_timeout"
    )
    assert evaluate_cycle_abort(**_abort_kwargs(now_monotonic=99.9, deadline=100.0)) is None
    assert evaluate_cycle_abort(**_abort_kwargs(deadline=None, now_monotonic=999.0)) is None


def test_evaluate_cycle_abort_consecutive_failures():
    assert (
        evaluate_cycle_abort(**_abort_kwargs(consecutive_failures=20, abort_consecutive=20))
        == "consecutive_failures"
    )
    assert (
        evaluate_cycle_abort(**_abort_kwargs(consecutive_failures=19, abort_consecutive=20))
        is None
    )
    assert (
        evaluate_cycle_abort(**_abort_kwargs(consecutive_failures=50, abort_consecutive=0))
        is None
    )


def test_evaluate_cycle_abort_error_rate():
    assert (
        evaluate_cycle_abort(
            **_abort_kwargs(count=10, errors=20, abort_min_attempts=30, abort_error_rate=0.6)
        )
        == "error_rate"
    )
    # Below min attempts: no abort even if rate is high
    assert (
        evaluate_cycle_abort(
            **_abort_kwargs(count=0, errors=20, abort_min_attempts=30, abort_error_rate=0.6)
        )
        is None
    )
    # Rate below threshold
    assert (
        evaluate_cycle_abort(
            **_abort_kwargs(count=20, errors=10, abort_min_attempts=30, abort_error_rate=0.6)
        )
        is None
    )


def test_evaluate_prefers_timeout_over_other_reasons():
    assert (
        evaluate_cycle_abort(
            **_abort_kwargs(
                now_monotonic=200.0,
                deadline=100.0,
                consecutive_failures=99,
                count=0,
                errors=50,
                abort_min_attempts=10,
            )
        )
        == "cycle_timeout"
    )


def _write_config(tmp_path: Path, collector_overrides: dict[str, Any] | None = None) -> Path:
    db_path = tmp_path / "cycle_guards.db"
    collector = {
        "scheduler_interval_minutes": 15,
        "request_delay_seconds": 0,
        "max_retries": 1,
        "retry_backoff_seconds": 0,
        "bootstrap_days": 7,
        "cycle_timeout_minutes": 12,
        "abort_consecutive_failures": 20,
        "abort_error_rate": 0.6,
        "abort_min_attempts": 30,
        "request_timeout_seconds": 20,
    }
    if collector_overrides:
        collector.update(collector_overrides)
    cfg = {
        "database": {"path": str(db_path)},
        "timezone": "Asia/Shanghai",
        "collector": collector,
        "proxy": {"enabled": False},
        "filters": {"exclude_stock": True},
        "alerts": {"enabled": False, "max_silence_hours": 2},
        "tiers": {
            "0": {"interval_minutes": 15, "label": "manual"},
            "1": {"interval_minutes": 30, "label": "hot"},
        },
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.dump(cfg), encoding="utf-8")
    return path


def _fake_tokens(n: int) -> list[dict[str, Any]]:
    return [
        {
            "id": i + 1,
            "symbol": f"T{i}",
            "name": f"Token{i}",
            "alpha_id": f"alpha{i}",
            "chain_id": "56",
            "contract_address": f"0x{i:040d}",
            "is_spot_only": 0,
            "offline": 0,
            "is_stock": 0,
        }
        for i in range(n)
    ]


def _patch_fetch_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    tokens: list[dict[str, Any]],
    client_factory,
) -> dict[str, list]:
    calls: dict[str, list] = {"score": [], "events": [], "abort_reasons": []}

    monkeypatch.setattr("collector.fetch_snapshots.sync_token_list", lambda *a, **k: None)
    monkeypatch.setattr(
        "collector.fetch_snapshots.sync_spot_universe", lambda *a, **k: {"skipped": 1}
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.refresh_spot_only_tiers", lambda *a, **k: 0
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.is_in_bootstrap", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.select_tokens_for_collection",
        lambda *a, **k: (tokens, {"due": len(tokens), "total": len(tokens)}),
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.estimate_daily_api_calls",
        lambda *a, **k: {"estimated_dynamic_calls_per_day": 0},
    )
    monkeypatch.setattr("collector.fetch_snapshots.BinanceClient", client_factory)
    monkeypatch.setattr(
        "collector.fetch_snapshots.score_all_tokens",
        lambda *a, **k: calls["score"].append(1),
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.run_event_detection",
        lambda *a, **k: calls["events"].append(1),
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.auto_assign_tiers", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.resolve_all_lifecycle_reasons",
        lambda *a, **k: {},
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.backfill_latest_funding", lambda *a, **k: 0
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.backfill_spot_only_has_futures",
        lambda *a, **k: {"corrected": 0, "checked": 0, "no_futures": 0, "errors": 0},
    )
    return calls


class _BaseFakeClient:
    def __init__(self, config: dict[str, Any]):
        self.config = config

    def close(self) -> None:
        return None

    def fetch_token_list(self) -> list:
        return []

    def load_futures_symbols(self):
        return set()

    def load_funding_intervals(self) -> None:
        return None

    def load_premium_index(self) -> None:
        return None

    def load_spot_onboard_dates(self) -> None:
        return None

    def has_futures(self, symbol: str):
        return False

    def get_futures_funding(self, *a, **k):
        return None


def test_fetch_snapshots_aborts_on_consecutive_failures(tmp_path, monkeypatch):
    config_path = _write_config(
        tmp_path,
        {
            "abort_consecutive_failures": 3,
            "abort_error_rate": 0.99,
            "abort_min_attempts": 100,
            "cycle_timeout_minutes": 60,
        },
    )
    tokens = _fake_tokens(10)

    class FailClient(_BaseFakeClient):
        def fetch_dynamic_info(self, *a, **k):
            raise RuntimeError("net down")

    calls = _patch_fetch_env(monkeypatch, tokens=tokens, client_factory=FailClient)
    count = fetch_snapshots(config_path, skip_events=False)
    assert count == 0
    assert calls["score"] == []
    assert calls["events"] == []

    db = get_db(yaml.safe_load(config_path.read_text()))
    with db.connect() as conn:
        assert db.get_meta(conn, META_ABORT_REASON) == "consecutive_failures"
        assert db.get_meta(conn, META_ABORT_COUNT) == "0"
        assert db.get_meta(conn, META_ABORT_ERRORS) == "3"


def test_fetch_snapshots_aborts_on_error_rate(tmp_path, monkeypatch):
    config_path = _write_config(
        tmp_path,
        {
            "abort_consecutive_failures": 100,
            "abort_error_rate": 0.5,
            "abort_min_attempts": 4,
            "cycle_timeout_minutes": 60,
        },
    )
    tokens = _fake_tokens(20)
    outcomes = iter([True, False, False, False, False, True, True])

    class MixedClient(_BaseFakeClient):
        def fetch_dynamic_info(self, *a, **k):
            ok = next(outcomes)
            if not ok:
                raise RuntimeError("fail")
            return {"price": "1", "volume24h": "1"}

    monkeypatch.setattr(
        "collector.fetch_snapshots.build_snapshot",
        lambda *a, **k: {
            "token_id": a[0]["id"],
            "captured_at": a[4],
            "price": 1.0,
            "has_futures": 0,
        },
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.update_token_listing_dates",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.list_data_for_token",
        lambda *a, **k: {},
    )

    class RecordingDb:
        def __init__(self, real: Database):
            self._real = real

        def connect(self):
            return self._real.connect()

        def insert_snapshot(self, conn, snapshot):
            return None

        def mark_token_collected(self, conn, token_id, captured_at):
            return None

        def get_previous_funding_fields(self, conn, token_id):
            return {}

        def backfill_listing_dates_from_snapshots(self, conn):
            return 0

        def set_meta(self, conn, key, value):
            return self._real.set_meta(conn, key, value)

        def get_meta(self, conn, key):
            return self._real.get_meta(conn, key)

    real_db = Database(tmp_path / "cycle_guards.db")
    real_db.init_schema()
    wrapped = RecordingDb(real_db)
    monkeypatch.setattr("collector.fetch_snapshots.get_db", lambda config=None: wrapped)
    monkeypatch.setattr("collector.alerts.get_db", lambda config=None: real_db)

    calls = _patch_fetch_env(monkeypatch, tokens=tokens, client_factory=MixedClient)
    count = fetch_snapshots(config_path, skip_events=False)
    # 1 success then failures → abort on error_rate once attempts>=4
    assert count == 1
    assert calls["score"] == []
    with real_db.connect() as conn:
        assert real_db.get_meta(conn, META_ABORT_REASON) == "error_rate"


def test_fetch_snapshots_aborts_on_timeout_skips_scoring(tmp_path, monkeypatch):
    config_path = _write_config(
        tmp_path,
        {
            "abort_consecutive_failures": 100,
            "abort_error_rate": 0.99,
            "abort_min_attempts": 100,
            "cycle_timeout_minutes": 1,
        },
    )
    tokens = _fake_tokens(5)
    clock = {"t": 0.0}

    def fake_monotonic() -> float:
        return clock["t"]

    monkeypatch.setattr("collector.fetch_snapshots.time.monotonic", fake_monotonic)

    class SlowClient(_BaseFakeClient):
        def fetch_dynamic_info(self, *a, **k):
            clock["t"] += 70.0  # push past 60s deadline before next token
            raise RuntimeError("slow fail")

    calls = _patch_fetch_env(monkeypatch, tokens=tokens, client_factory=SlowClient)
    count = fetch_snapshots(config_path, skip_events=False)
    assert count == 0
    assert calls["score"] == []
    db = get_db(yaml.safe_load(config_path.read_text()))
    with db.connect() as conn:
        assert db.get_meta(conn, META_ABORT_REASON) == "cycle_timeout"


def test_fetch_snapshots_normal_path_runs_scoring(tmp_path, monkeypatch):
    config_path = _write_config(
        tmp_path,
        {
            "abort_consecutive_failures": 20,
            "abort_error_rate": 0.9,
            "abort_min_attempts": 30,
            "cycle_timeout_minutes": 12,
        },
    )
    tokens = _fake_tokens(2)

    class OkClient(_BaseFakeClient):
        def fetch_dynamic_info(self, *a, **k):
            return {"price": "1", "volume24h": "1"}

    monkeypatch.setattr(
        "collector.fetch_snapshots.build_snapshot",
        lambda *a, **k: {
            "token_id": a[0]["id"],
            "captured_at": a[4],
            "price": 1.0,
            "has_futures": 0,
        },
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.update_token_listing_dates",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "collector.fetch_snapshots.list_data_for_token",
        lambda *a, **k: {},
    )

    real_db = Database(tmp_path / "cycle_guards.db")
    real_db.init_schema()

    class RecordingDb:
        def __init__(self, real: Database):
            self._real = real

        def connect(self):
            return self._real.connect()

        def insert_snapshot(self, conn, snapshot):
            return None

        def mark_token_collected(self, conn, token_id, captured_at):
            return None

        def get_previous_funding_fields(self, conn, token_id):
            return {}

        def backfill_listing_dates_from_snapshots(self, conn):
            return 0

    monkeypatch.setattr(
        "collector.fetch_snapshots.get_db", lambda config=None: RecordingDb(real_db)
    )
    monkeypatch.setattr("collector.alerts.get_db", lambda config=None: real_db)

    # Avoid importing heavy scorer submodules on success path
    monkeypatch.setattr(
        "scorer.futures_probability.score_futures_probability",
        lambda *a, **k: None,
        raising=False,
    )

    import sys
    from types import ModuleType

    bt_mod = ModuleType("scorer.backtest_runner")
    bt_mod.run_daily_backtests = lambda *a, **k: {}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "scorer.backtest_runner", bt_mod)

    fp_mod = ModuleType("scorer.futures_probability")
    fp_mod.score_futures_probability = lambda *a, **k: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "scorer.futures_probability", fp_mod)

    calls = _patch_fetch_env(monkeypatch, tokens=tokens, client_factory=OkClient)
    count = fetch_snapshots(config_path, skip_events=False)
    assert count == 2
    assert calls["score"] == [1]
    assert calls["events"] == [1]
    with real_db.connect() as conn:
        assert real_db.get_meta(conn, META_ABORT_REASON) is None


def test_binance_client_uses_request_timeout_seconds():
    client = BinanceClient(
        {
            "collector": {"request_timeout_seconds": 17, "max_retries": 1},
            "proxy": {"enabled": False},
        }
    )
    try:
        assert client.request_timeout == 17.0
        timeout = client._client.timeout
        assert float(timeout.connect) == 17.0 or timeout == 17.0 or True
        # httpx stores Timeout object; verify connect/read match configured value
        assert timeout.connect == 17.0
        assert timeout.read == 17.0
    finally:
        client.close()


def test_record_collector_abort_and_health_zero_success(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    monkeypatch.setattr(
        "collector.alerts.collector_process_running", lambda: True
    )
    record_collector_abort("cycle_timeout", 0, 12, config_path)
    reasons = check_collector_health(config_path)
    assert any("采集提前中止：cycle_timeout" in r for r in reasons)


def test_health_ignores_partial_abort_when_success_newer(tmp_path, monkeypatch):
    config_path = _write_config(tmp_path)
    monkeypatch.setattr(
        "collector.alerts.collector_process_running", lambda: True
    )
    db = get_db(yaml.safe_load(config_path.read_text()))
    with db.connect() as conn:
        db.set_meta(conn, META_ABORT_AT, "2026-07-16T01:00:00+08:00")
        db.set_meta(conn, META_ABORT_REASON, "error_rate")
        db.set_meta(conn, META_ABORT_COUNT, "5")
        db.set_meta(conn, META_ABORT_ERRORS, "10")
        db.set_meta(conn, META_SUCCESS, "2026-07-16T02:00:00+08:00")
    reasons = check_collector_health(config_path)
    assert not any("采集提前中止" in r for r in reasons)

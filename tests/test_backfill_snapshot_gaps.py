from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from collector.backfill_gap_math import (
    build_kline_close_index,
    find_collection_gaps,
    funding_timestamps_in_range,
    generate_backfill_slots,
    kline_interval_for_period,
    price_for_slot,
)
from collector.backfill_snapshot_gaps import backfill_token_gaps
from db.models import Database, load_config
from db.repositories import snapshots as snapshot_repo
from db.repositories.snapshots import SNAPSHOT_SOURCE_KLINE
from db.timezone import now_datetime


def _iso(dt):
    return dt.replace(microsecond=0).isoformat()


def test_tier0_six_hour_gap_slots():
    now = now_datetime()
    start = now - timedelta(hours=6)
    times = [_iso(start)]
    gaps = find_collection_gaps(times, period_minutes=15, now=now)
    assert len(gaps) == 1
    slots = generate_backfill_slots(gaps[0][0], gaps[0][1], period_minutes=15, existing_times=set(times))
    # 6h at 15m ≈ 24 slots (360/15)
    assert 22 <= len(slots) <= 25


def test_tier5_eight_hour_cadence_not_fifteen_minute():
    now = now_datetime()
    start = now - timedelta(hours=24)
    times = [_iso(start)]
    gaps = find_collection_gaps(times, period_minutes=8 * 60, now=now)
    assert len(gaps) == 1
    slots_t5 = generate_backfill_slots(
        gaps[0][0], gaps[0][1], period_minutes=8 * 60, existing_times=set(times)
    )
    slots_t0 = generate_backfill_slots(
        gaps[0][0], gaps[0][1], period_minutes=15, existing_times=set(times)
    )
    assert len(slots_t5) < len(slots_t0)
    assert 1 <= len(slots_t5) <= 4
    assert len(slots_t0) >= 80


def test_gap_below_double_period_not_detected():
    now = now_datetime()
    t0 = now - timedelta(minutes=40)
    t1 = now - timedelta(minutes=10)
    gaps = find_collection_gaps([_iso(t0), _iso(t1)], period_minutes=15, now=now)
    assert gaps == []


def test_price_for_slot_from_klines():
    base = now_datetime().replace(minute=0, second=0)
    open_ms = int(base.timestamp() * 1000)
    klines = [[open_ms, "1", "2", "0.5", "1.5", "100"]]
    idx = build_kline_close_index(klines, interval="15m")
    slot = _iso(base + timedelta(minutes=5))
    price = price_for_slot(idx, slot, kline_interval="15m", period_minutes=15)
    assert price == 1.5


def test_funding_timestamps_in_range():
    base_ms = int(now_datetime().timestamp() * 1000)
    rows = [
        {"fundingTime": base_ms - 8 * 3600_000, "fundingRate": "0.0001"},
        {"fundingTime": base_ms, "fundingRate": "-0.0002"},
    ]
    out = funding_timestamps_in_range(
        rows,
        start_ms=base_ms - 1000,
        end_ms=base_ms + 1000,
    )
    assert len(out) == 1
    assert out[0][1] == pytest.approx(-0.0002)
    assert out[0][2] == 8


def test_insert_backfill_does_not_overwrite_live(tmp_path: Path):
    db = Database(tmp_path / "bf.db")
    db.init_schema()
    captured = now_datetime().replace(microsecond=0).isoformat()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address, tier, offline
            ) VALUES ('a1', 'TST', '56', '0x1', 0, 0)
            """
        )
        tid = int(conn.execute("SELECT id FROM tokens").fetchone()[0])
        snapshot_repo.insert_snapshot(
            conn,
            {
                "token_id": tid,
                "captured_at": captured,
                "price": 99.0,
                "top10_pct": 50.0,
                "snapshot_source": "live",
            },
        )
        ok = snapshot_repo.insert_backfill_snapshot_ignore(
            conn,
            {"token_id": tid, "captured_at": captured, "price": 1.0},
        )
        assert ok is False
        row = conn.execute(
            "SELECT price, top10_pct FROM snapshots WHERE token_id=?",
            (tid,),
        ).fetchone()
        assert float(row["price"]) == 99.0
        assert float(row["top10_pct"]) == 50.0


def test_merge_backfill_funding_on_existing_kline_row(tmp_path: Path):
    db = Database(tmp_path / "bf2.db")
    db.init_schema()
    captured = now_datetime().replace(microsecond=0).isoformat()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address, tier, offline
            ) VALUES ('a2', 'FUT', '56', '0x2', 1, 0)
            """
        )
        tid = int(conn.execute("SELECT id FROM tokens").fetchone()[0])
        snapshot_repo.insert_backfill_snapshot_ignore(
            conn,
            {"token_id": tid, "captured_at": captured, "price": 10.0},
        )
        snapshot_repo.merge_backfill_funding(
            conn,
            tid,
            captured,
            last_funding_rate=-0.001,
            funding_interval_hours=4,
        )
        row = conn.execute(
            "SELECT price, last_funding_rate, funding_interval_hours, funding_rate, snapshot_source "
            "FROM snapshots WHERE token_id=?",
            (tid,),
        ).fetchone()
        assert float(row["price"]) == 10.0
        assert float(row["last_funding_rate"]) == pytest.approx(-0.001)
        assert int(row["funding_interval_hours"]) == 4
        assert row["funding_rate"] is None
        assert row["snapshot_source"] == SNAPSHOT_SOURCE_KLINE


def test_dry_run_writes_nothing(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "bf3.db")
    db.init_schema()
    config = load_config()
    now = now_datetime()
    t_old = (now - timedelta(hours=3)).replace(microsecond=0).isoformat()

    class _Client:
        def has_futures(self, symbol):
            return False

        def close(self):
            pass

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address, tier, offline, is_spot_only, spot_pair
            ) VALUES ('a3', 'DRY', '56', '0x3', 0, 0, 0, 'DRYUSDT')
            """
        )
        tid = int(conn.execute("SELECT id FROM tokens").fetchone()[0])
        conn.execute(
            "INSERT INTO snapshots (token_id, captured_at, price, top10_pct) VALUES (?, ?, 1, 90)",
            (tid, t_old),
        )
        row = conn.execute("SELECT * FROM tokens WHERE id=?", (tid,)).fetchone()

        def _no_klines(*args, **kwargs):
            return [], "none"

        monkeypatch.setattr(
            "collector.backfill_snapshot_gaps._fetch_klines_for_token",
            _no_klines,
        )
        stats = backfill_token_gaps(
            conn,
            _Client(),
            row,
            config,
            since=now - timedelta(hours=24),
            now=now,
            dry_run=True,
        )
        assert stats.get("gaps", 0) >= 1
        count = conn.execute("SELECT COUNT(*) FROM snapshots WHERE token_id=?", (tid,)).fetchone()[0]
        assert count == 1


def test_kline_interval_selection():
    assert kline_interval_for_period(15) == "15m"
    assert kline_interval_for_period(30) == "15m"
    assert kline_interval_for_period(60) == "1h"
    assert kline_interval_for_period(480) == "1h"

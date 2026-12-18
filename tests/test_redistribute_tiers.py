from __future__ import annotations

from pathlib import Path

from collector.tier_manager import (
    AUTO_TIER_MAX,
    AUTO_TIER_MIN,
    priority_score,
    redistribute_tiers_2_to_9,
)
from db.models import Database, load_config


def _row(**fields):
    defaults = {
        "top10_pct": 0,
        "harvest_score": 0,
        "phase": "unknown",
        "in_watchlist": 0,
        "has_futures": 0,
        "symbol": "X",
    }
    defaults.update(fields)
    return defaults


def test_priority_score_coefficients():
    top10_min = 95.0
    assert priority_score(_row(), top10_min) == 0.0
    assert priority_score(_row(in_watchlist=1), top10_min) == 1000.0
    assert priority_score(_row(phase="harvest"), top10_min) == 500.0
    assert priority_score(_row(phase="harvest", top10_pct=95), top10_min) == 500 + 200 + 95 * 3
    assert priority_score(_row(phase="accumulation", top10_pct=95), top10_min) == 300 + 100 + 95 * 3
    assert priority_score(_row(phase="distribution"), top10_min) == 50.0
    assert priority_score(_row(has_futures=1), top10_min) == 150.0
    assert priority_score(_row(harvest_score=10), top10_min) == 20.0
    assert priority_score(_row(top10_pct=10), top10_min) == 30.0


def test_redistribute_tiers_2_to_9_even_and_protects_01(tmp_path: Path):
    db = Database(tmp_path / "redist.db")
    db.init_schema()
    config = load_config()

    with db.connect() as conn:
        # 0 and 1 must not move
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address,
                tier, tier_locked, offline, is_stock, is_manual, is_spot_only
            ) VALUES
              ('a0', 'T0', '1', '0xa0', 0, 1, 0, 0, 1, 0),
              ('a1', 'T1', '1', '0xa1', 1, 0, 0, 0, 0, 0)
            """
        )
        # 16 tokens in tier 2 → should become 2 per tier across 2-9
        for i in range(16):
            is_spot = 1 if i % 2 == 0 else 0
            locked = 1 if i == 0 else 0
            conn.execute(
                """
                INSERT INTO tokens (
                    alpha_id, symbol, chain_id, contract_address,
                    tier, tier_locked, offline, is_stock, is_manual, is_spot_only
                ) VALUES (?, ?, '1', ?, 2, ?, 0, 0, 0, ?)
                """,
                (f"r{i}", f"R{i:02d}", f"0xr{i}", locked, is_spot),
            )
            tid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                """
                INSERT INTO snapshots (token_id, captured_at, top10_pct, has_futures)
                VALUES (?, '2026-07-16T00:00:00+08:00', ?, ?)
                """,
                (tid, float(100 - i), 1 if i < 3 else 0),
            )
        conn.commit()

        result = redistribute_tiers_2_to_9(conn, db, config)
        assert result["total"] == 16
        assert sum(result["per_tier"].values()) == 16
        for t in range(AUTO_TIER_MIN, AUTO_TIER_MAX + 1):
            assert result["per_tier"][t] == 2

        tiers = {
            r["symbol"]: int(r["tier"])
            for r in conn.execute("SELECT symbol, tier FROM tokens")
        }
        assert tiers["T0"] == 0
        assert tiers["T1"] == 1
        for i in range(16):
            assert AUTO_TIER_MIN <= tiers[f"R{i:02d}"] <= AUTO_TIER_MAX

        # Highest score (R00: futures + high top10) should be in earliest tiers
        assert tiers["R00"] == 2
        assert int(
            conn.execute("SELECT tier_locked FROM tokens WHERE symbol='R00'").fetchone()[0]
        ) == 0

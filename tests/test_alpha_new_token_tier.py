from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from collector.fetch_token_list import normalize_token
from collector.tier_manager import AUTO_TIER_MAX, AUTO_TIER_MIN, graduate_new_alpha_tiers
from db.models import Database, load_config
from db.timezone import now_datetime


def test_normalize_token_new_alpha_is_tier1_locked():
    config = load_config()
    raw = {
        "alphaId": "ALPHA_999",
        "symbol": "NEW",
        "name": "New Coin",
        "chainId": "56",
        "chainName": "BSC",
        "contractAddress": "0xabc",
        "listingTime": int(now_datetime().timestamp() * 1000),
        "offline": False,
        "stockState": False,
    }
    token = normalize_token(raw, config)
    assert token is not None
    assert token["tier"] == 1
    assert token["tier_locked"] == 1


def test_graduate_new_alpha_tiers_after_observation_window(tmp_path: Path):
    db = Database(tmp_path / "new_alpha_tier.db")
    db.init_schema()
    config = load_config()
    old_listed = (now_datetime() - timedelta(days=8)).isoformat()

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                tier, tier_locked, offline, is_stock, is_manual,
                source_type, alpha_listed_at, created_at
            ) VALUES (
                'a_old', 'OLD', 'Old Alpha', '56', '0xold',
                1, 1, 0, 0, 0, 'alpha', ?, ?
            )
            """,
            (old_listed, old_listed),
        )
        tid = conn.execute("SELECT id FROM tokens WHERE symbol='OLD'").fetchone()[0]
        conn.execute(
            """
            INSERT INTO snapshots (token_id, captured_at, top10_pct, has_futures)
            VALUES (?, '2026-07-16T00:00:00+08:00', 96, 0)
            """,
            (tid,),
        )
        conn.commit()

        result = graduate_new_alpha_tiers(conn, db, config)
        conn.commit()
        row = conn.execute("SELECT tier, tier_locked FROM tokens WHERE id=?", (tid,)).fetchone()

    assert result["graduated"] == 1
    assert int(row["tier_locked"]) == 0
    assert AUTO_TIER_MIN <= int(row["tier"]) <= AUTO_TIER_MAX

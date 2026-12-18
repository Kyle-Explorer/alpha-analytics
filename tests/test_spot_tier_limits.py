from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from collector.tier_manager import (
    ARCHIVED_TIER,
    SPOT_TIER_BOOTSTRAP_UNTIL_META,
    refresh_spot_only_tiers,
    spot_collectible_limit,
    steady_tier_for_spot_universe,
)
from dashboard.tabs.tier_management import merge_standards_with_tier_counts
from db.models import Database, load_config
from db.timezone import now_datetime

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


@pytest.fixture
def spot_config() -> dict:
    cfg = load_config()
    cfg = {
        **cfg,
        "spot_universe": {
            **(cfg.get("spot_universe") or {}),
            "collectible_limit": 200,
            "top_tier_locked_count": 20,
            "tier_bootstrap_days": 7,
        },
    }
    return cfg


def test_steady_tier_for_spot_universe_collectible_mapping():
    assert steady_tier_for_spot_universe(10, top_locked=20, collectible_limit=200) == 1
    assert steady_tier_for_spot_universe(50, top_locked=20, collectible_limit=200) == 2
    # auto_archive_excess=False (default) → tier 3 instead of archive
    assert steady_tier_for_spot_universe(201, top_locked=20, collectible_limit=200) == 3
    assert steady_tier_for_spot_universe(None, top_locked=20, collectible_limit=200) == 3
    assert (
        steady_tier_for_spot_universe(
            None,
            "market_cap_top200",
            top_locked=20,
            collectible_limit=200,
        )
        == 2
    )
    assert (
        steady_tier_for_spot_universe(
            201,
            top_locked=20,
            collectible_limit=200,
            auto_archive_excess=True,
        )
        == ARCHIVED_TIER
    )


def test_spot_collectible_limit_falls_back_to_market_cap_rank_limit():
    cfg = {"spot_universe": {"market_cap_rank_limit": 150}}
    assert spot_collectible_limit(cfg) == 150
    cfg2 = {"spot_universe": {"collectible_limit": 200, "market_cap_rank_limit": 150}}
    assert spot_collectible_limit(cfg2) == 200


def _insert_spot_token(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    tier: int = 2,
    tier_locked: int = 0,
    is_manual: int = 0,
    market_cap_rank: int | None = None,
    spot_source_kind: str | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO tokens (
            alpha_id, symbol, chain_id, contract_address,
            tier, tier_locked, offline, is_stock, is_manual, is_spot_only,
            market_cap_rank, spot_source_kind
        ) VALUES (?, ?, 'SPOT', ?, ?, ?, 0, 0, ?, 1, ?, ?)
        """,
        (
            f"SPOTONLY:{symbol}",
            symbol,
            f"{symbol}USDT",
            tier,
            tier_locked,
            is_manual,
            market_cap_rank,
            spot_source_kind,
        ),
    )
    return int(cur.lastrowid)


def _insert_alpha_token(conn: sqlite3.Connection, symbol: str, *, tier: int = 3) -> int:
    cur = conn.execute(
        """
        INSERT INTO tokens (
            alpha_id, symbol, chain_id, contract_address,
            tier, tier_locked, offline, is_stock, is_manual, is_spot_only
        ) VALUES (?, ?, '1', ?, ?, 0, 0, 0, 0, 0)
        """,
        (f"alpha-{symbol}", symbol, f"0x{symbol}", tier),
    )
    return int(cur.lastrowid)


def test_refresh_spot_only_tiers_archives_excess_and_protects_tier0(tmp_path: Path, spot_config: dict):
    spot_config = {
        **spot_config,
        "spot_universe": {
            **spot_config["spot_universe"],
            "auto_archive_excess": True,
        },
    }
    db = Database(tmp_path / "spot_tiers.db")
    db.init_schema()
    with db.connect() as conn:
        past = (now_datetime() - timedelta(days=1)).replace(microsecond=0).isoformat()
        db.set_meta(conn, SPOT_TIER_BOOTSTRAP_UNTIL_META, past)

        tier0_id = _insert_spot_token(conn, "MAN0", tier=0, is_manual=1, market_cap_rank=999)
        in_pool_id = _insert_spot_token(conn, "INPOOL", tier=2, market_cap_rank=50)
        excess_id = _insert_spot_token(conn, "EXCESS", tier=3, market_cap_rank=250)
        archived_id = _insert_spot_token(conn, "WAS10", tier=10, market_cap_rank=50)
        alpha_id = _insert_alpha_token(conn, "ALPHA", tier=4)
        conn.commit()

        updated = refresh_spot_only_tiers(conn, db, spot_config)
        assert updated >= 2

        tiers = {
            int(r["id"]): int(r["tier"])
            for r in conn.execute("SELECT id, tier FROM tokens ORDER BY id")
        }
        assert tiers[tier0_id] == 0
        assert tiers[in_pool_id] == 2
        assert tiers[excess_id] == ARCHIVED_TIER
        assert tiers[archived_id] == 2
        assert tiers[alpha_id] == 4


def test_refresh_keeps_2_to_9_when_archive_disabled(tmp_path: Path, spot_config: dict):
    spot_config = {
        **spot_config,
        "spot_universe": {
            **spot_config["spot_universe"],
            "auto_archive_excess": False,
        },
    }
    db = Database(tmp_path / "spot_no_archive.db")
    db.init_schema()
    with db.connect() as conn:
        past = (now_datetime() - timedelta(days=1)).replace(microsecond=0).isoformat()
        db.set_meta(conn, SPOT_TIER_BOOTSTRAP_UNTIL_META, past)
        keep_id = _insert_spot_token(conn, "KEEP7", tier=7, market_cap_rank=500)
        conn.commit()
        refresh_spot_only_tiers(conn, db, spot_config)
        tier = conn.execute("SELECT tier FROM tokens WHERE id = ?", (keep_id,)).fetchone()["tier"]
        assert int(tier) == 7


def test_refresh_spot_only_tiers_bootstrap_archives_non_collectible(tmp_path: Path, spot_config: dict):
    spot_config = {
        **spot_config,
        "spot_universe": {
            **spot_config["spot_universe"],
            "auto_archive_excess": True,
        },
    }
    db = Database(tmp_path / "spot_bootstrap.db")
    db.init_schema()
    with db.connect() as conn:
        future = (now_datetime() + timedelta(days=3)).replace(microsecond=0).isoformat()
        db.set_meta(conn, SPOT_TIER_BOOTSTRAP_UNTIL_META, future)

        collectible_id = _insert_spot_token(conn, "COL", tier=2, market_cap_rank=10)
        extra_id = _insert_spot_token(
            conn,
            "EXTRA",
            tier=2,
            market_cap_rank=None,
            spot_source_kind="listing_2026",
        )
        conn.commit()

        refresh_spot_only_tiers(conn, db, spot_config)
        tiers = {
            int(r["id"]): int(r["tier"])
            for r in conn.execute("SELECT id, tier FROM tokens ORDER BY id")
        }
        assert tiers[collectible_id] == 1
        assert tiers[extra_id] == ARCHIVED_TIER


def test_merge_standards_with_tier_counts():
    standards = [
        {"等级": "0级 · 手动高频", "名额": "仅手动添加", "频率": "每 15 分钟", "说明": "…"},
        {"等级": "自动排序依据", "名额": "—", "频率": "—", "说明": "…"},
    ]
    merged = merge_standards_with_tier_counts(standards, {0: 3, 1: 12})
    assert merged[0]["当前数量"] == "3"
    assert merged[1]["当前数量"] == "—"

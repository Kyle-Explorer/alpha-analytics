from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from collector.tier_manager import (
    ARCHIVED_TIER,
    TIER_AUTO_REDISTRIBUTION_DONE_META,
    TIER_REDISTRIBUTION_AT_META,
    auto_assign_tiers,
    is_due_for_collection,
)
from db.migrate import apply_numbered_migrations
from db.models import Database, load_config
from db.repositories import tokens as token_repo
from db.timezone import now_datetime

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def _token_row(**fields) -> dict:
    defaults = {
        "tier": 1,
        "last_collected_at": None,
        "collect_interval_minutes": None,
    }
    defaults.update(fields)
    return defaults


@pytest.fixture
def config() -> dict:
    return load_config()


@pytest.fixture
def tier_conn(tmp_path: Path) -> sqlite3.Connection:
    db_path = tmp_path / "tier_remap.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    return conn


def _insert_token(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    tier: int = 3,
    tier_locked: int = 0,
    offline: int = 0,
    is_stock: int = 0,
    is_manual: int = 0,
    is_spot_only: int = 0,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO tokens (
            alpha_id, symbol, chain_id, contract_address,
            tier, tier_locked, offline, is_stock, is_manual, is_spot_only
        ) VALUES (?, ?, '1', ?, ?, ?, ?, ?, ?, ?)
        """,
        (f"alpha-{symbol}", symbol, f"0x{symbol}", tier, tier_locked, offline, is_stock, is_manual, is_spot_only),
    )
    return int(cur.lastrowid)


def test_scheduler_interval_matches_finest_tier(config: dict):
    from collector.tier_manager import min_tier_interval_minutes, scheduler_interval_minutes

    assert min_tier_interval_minutes(config) == 15
    assert scheduler_interval_minutes(config) == 15
    assert scheduler_interval_minutes({**config, "collector": {**config["collector"], "scheduler_interval_minutes": 30}}) == 15


def test_tier_migration_maps_5_to_10_and_schedules_redistribution(tier_conn: sqlite3.Connection):
    for tier in range(6):
        _insert_token(tier_conn, f"T{tier}", tier=tier)
    tier_conn.commit()

    apply_numbered_migrations(tier_conn)
    tier_conn.commit()

    rows = {
        int(r["tier"]): int(r["cnt"])
        for r in tier_conn.execute("SELECT tier, COUNT(*) AS cnt FROM tokens GROUP BY tier")
    }
    assert rows == {0: 1, 1: 1, 2: 1, 3: 1, 4: 1, 10: 1}
    assert 5 not in rows

    migration_at = tier_conn.execute(
        "SELECT value FROM app_meta WHERE key = 'tier_migration_at'"
    ).fetchone()
    redistribution_at = tier_conn.execute(
        "SELECT value FROM app_meta WHERE key = ?",
        (TIER_REDISTRIBUTION_AT_META,),
    ).fetchone()
    assert migration_at is not None
    assert redistribution_at is not None

    v2 = tier_conn.execute(
        "SELECT description FROM schema_migrations WHERE version = 2"
    ).fetchone()
    assert v2["description"] == "tier_remap_0_to_10"

    apply_numbered_migrations(tier_conn)
    tier_conn.commit()
    count_v2 = tier_conn.execute(
        "SELECT COUNT(*) FROM schema_migrations WHERE version = 2"
    ).fetchone()[0]
    assert count_v2 == 1


def test_is_due_for_collection_new_intervals(config: dict):
    now = now_datetime()

    assert is_due_for_collection(_token_row(tier=ARCHIVED_TIER), config, now=now) is False

    recent = (now - timedelta(minutes=10)).isoformat()
    assert is_due_for_collection(_token_row(tier=1, last_collected_at=recent), config, now=now) is False
    due = (now - timedelta(minutes=31)).isoformat()
    assert is_due_for_collection(_token_row(tier=1, last_collected_at=due), config, now=now) is True

    tier9_recent = (now - timedelta(days=3)).isoformat()
    assert is_due_for_collection(_token_row(tier=9, last_collected_at=tier9_recent), config, now=now) is False
    tier9_due = (now - timedelta(days=8)).isoformat()
    assert is_due_for_collection(_token_row(tier=9, last_collected_at=tier9_due), config, now=now) is True

    tier0_recent = (now - timedelta(minutes=10)).isoformat()
    assert (
        is_due_for_collection(
            _token_row(tier=0, last_collected_at=tier0_recent, collect_interval_minutes=15),
            config,
            now=now,
        )
        is False
    )
    tier0_due = (now - timedelta(minutes=16)).isoformat()
    assert (
        is_due_for_collection(
            _token_row(tier=0, last_collected_at=tier0_due, collect_interval_minutes=15),
            config,
            now=now,
        )
        is True
    )


def test_get_collectible_tokens_excludes_archived_tier(tier_conn: sqlite3.Connection):
    active_id = _insert_token(tier_conn, "ACTIVE", tier=9)
    archived_id = _insert_token(tier_conn, "ARCHIVED", tier=10)
    tier_conn.commit()

    rows = token_repo.get_collectible_tokens(tier_conn)
    ids = {int(r["id"]) for r in rows}
    assert active_id in ids
    assert archived_id not in ids


def test_get_collectible_tokens_keeps_offline_high_attention(tier_conn: sqlite3.Connection):
    t0 = _insert_token(tier_conn, "OFF0", tier=0, offline=1)
    t1 = _insert_token(tier_conn, "OFF1", tier=1, offline=1)
    t5 = _insert_token(tier_conn, "OFF5", tier=5, offline=1)
    archived = _insert_token(tier_conn, "OFF10", tier=10, offline=1)
    tier_conn.execute(
        "INSERT INTO snapshots (token_id, captured_at, price) VALUES (?, ?, 1.0)",
        (t5, now_datetime().isoformat()),
    )
    # Offline tier-5 with no snapshots must stay out.
    bare5 = _insert_token(tier_conn, "BARE5", tier=5, offline=1)
    tier_conn.commit()

    ids = {int(r["id"]) for r in token_repo.get_collectible_tokens(tier_conn)}
    assert t0 in ids
    assert t1 in ids
    assert t5 in ids
    assert archived not in ids
    assert bare5 not in ids


def test_is_due_offline_tier5_uses_daily_probe(config: dict):
    now = now_datetime()
    recent = (now - timedelta(hours=6)).isoformat()
    due = (now - timedelta(hours=25)).isoformat()
    assert (
        is_due_for_collection(
            _token_row(tier=5, offline=1, last_collected_at=recent),
            config,
            now=now,
        )
        is False
    )
    assert (
        is_due_for_collection(
            _token_row(tier=5, offline=1, last_collected_at=due),
            config,
            now=now,
        )
        is True
    )
    # Offline tier-1 keeps native 30m cadence.
    recent1 = (now - timedelta(minutes=10)).isoformat()
    due1 = (now - timedelta(minutes=31)).isoformat()
    assert (
        is_due_for_collection(
            _token_row(tier=1, offline=1, last_collected_at=recent1),
            config,
            now=now,
        )
        is False
    )
    assert (
        is_due_for_collection(
            _token_row(tier=1, offline=1, last_collected_at=due1),
            config,
            now=now,
        )
        is True
    )


def _past_bootstrap(db: Database, conn: sqlite3.Connection) -> None:
    started = (now_datetime() - timedelta(days=30)).replace(microsecond=0).isoformat()
    db.set_meta(conn, "bootstrap_started_at", started)


def test_auto_assign_frozen_before_redistribution_at(tmp_path: Path, config: dict):
    db = Database(tmp_path / "freeze.db")
    db.init_schema()
    with db.connect() as conn:
        _past_bootstrap(db, conn)
        future = (now_datetime() + timedelta(days=3)).replace(microsecond=0).isoformat()
        db.set_meta(conn, TIER_REDISTRIBUTION_AT_META, future)
        for i in range(5):
            _insert_token(conn, f"TOK{i}", tier=4)
        conn.commit()

        updated = auto_assign_tiers(conn, db, config)
        tiers = [int(r["tier"]) for r in conn.execute("SELECT tier FROM tokens ORDER BY symbol")]
        assert updated == 0
        assert tiers == [4, 4, 4, 4, 4]


def test_auto_assign_redistributes_after_redistribution_at(tmp_path: Path, config: dict):
    db = Database(tmp_path / "redist.db")
    db.init_schema()
    with db.connect() as conn:
        _past_bootstrap(db, conn)
        past = (now_datetime() - timedelta(days=1)).replace(microsecond=0).isoformat()
        db.set_meta(conn, TIER_REDISTRIBUTION_AT_META, past)

        keeper_id = _insert_token(conn, "KEEP1", tier=1)
        for i in range(24):
            _insert_token(conn, f"POOL{i:02d}", tier=4)
        conn.commit()

        updated = auto_assign_tiers(conn, db, config)
        assert updated > 0

        tier1_count = conn.execute("SELECT COUNT(*) FROM tokens WHERE tier = 1").fetchone()[0]
        assert tier1_count == 21  # existing tier1 + top 20 from pool

        keeper_tier = conn.execute("SELECT tier FROM tokens WHERE id = ?", (keeper_id,)).fetchone()["tier"]
        assert int(keeper_tier) == 1

        remaining = conn.execute(
            "SELECT COUNT(*) FROM tokens WHERE tier BETWEEN 2 AND 9"
        ).fetchone()[0]
        assert remaining == 4

        done_at = db.get_meta(conn, TIER_AUTO_REDISTRIBUTION_DONE_META)
        assert done_at is not None

        updated_again = auto_assign_tiers(conn, db, config)
        assert updated_again == 0
        tier1_count_again = conn.execute("SELECT COUNT(*) FROM tokens WHERE tier = 1").fetchone()[0]
        assert tier1_count_again == 21

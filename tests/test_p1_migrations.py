from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from db.migrate import apply_numbered_migrations
from db.models import Database


@pytest.fixture
def temp_conn(tmp_path: Path) -> sqlite3.Connection:
    db_path = tmp_path / "migrate_test.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    return conn


def test_apply_numbered_migrations_records_baseline(temp_conn: sqlite3.Connection):
    apply_numbered_migrations(temp_conn)
    temp_conn.commit()
    row = temp_conn.execute(
        "SELECT version, description FROM schema_migrations WHERE version = 1"
    ).fetchone()
    assert row is not None
    assert row["description"] == "baseline_legacy_migrate_schema"
    row2 = temp_conn.execute(
        "SELECT version, description FROM schema_migrations WHERE version = 2"
    ).fetchone()
    assert row2 is not None
    assert row2["description"] == "tier_remap_0_to_10"
    row5 = temp_conn.execute(
        "SELECT version, description FROM schema_migrations WHERE version = 5"
    ).fetchone()
    assert row5 is not None
    assert row5["description"] == "away_snapshot_runs"
    table = temp_conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'away_snapshot_runs'"
    ).fetchone()
    assert table is not None


def test_apply_numbered_migrations_is_idempotent(temp_conn: sqlite3.Connection):
    apply_numbered_migrations(temp_conn)
    apply_numbered_migrations(temp_conn)
    temp_conn.commit()
    count = temp_conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = 1").fetchone()[0]
    assert count == 1

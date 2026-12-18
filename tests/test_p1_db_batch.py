from __future__ import annotations

from pathlib import Path

import pytest

from db.models import Database


@pytest.fixture
def temp_db(tmp_path: Path) -> Database:
    db_path = tmp_path / "test.db"
    db = Database(db_path)
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE tokens (
                id INTEGER PRIMARY KEY,
                symbol TEXT NOT NULL,
                is_stock INTEGER DEFAULT 0,
                offline INTEGER DEFAULT 0,
                is_manual INTEGER DEFAULT 0
            );
            CREATE TABLE snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_id INTEGER NOT NULL,
                captured_at TEXT NOT NULL,
                top10_pct REAL,
                has_futures INTEGER DEFAULT 0,
                funding_rate REAL,
                last_funding_rate REAL,
                funding_interval_hours INTEGER,
                next_funding_time TEXT,
                futures_open_interest REAL,
                futures_ls_account_ratio REAL,
                futures_ls_position_ratio REAL
            );
            INSERT INTO tokens (id, symbol) VALUES (1, 'AAA'), (2, 'BBB');
            INSERT INTO snapshots (token_id, captured_at, top10_pct, has_futures, funding_rate)
            VALUES
              (1, '2026-07-14T00:00:00+08:00', 90.0, 1, NULL),
              (1, '2026-07-13T00:00:00+08:00', 85.0, 1, -0.01),
              (1, '2026-07-12T00:00:00+08:00', 80.0, 1, -0.02),
              (2, '2026-07-14T00:00:00+08:00', 50.0, 0, NULL);
            """
        )
        conn.commit()
    return db


def test_batch_top10_change_24h_map(temp_db: Database):
    with temp_db.connect() as conn:
        items = [
            {"token_id": 1, "captured_at": "2026-07-14T00:00:00+08:00", "top10_pct": 90.0},
            {"token_id": 2, "captured_at": "2026-07-14T00:00:00+08:00", "top10_pct": 50.0},
        ]
        result = temp_db._batch_top10_change_24h_map(conn, items)
    assert result[1] == pytest.approx(5.0)
    assert result[2] is None


def test_enrich_table_rows_bulk_funding_coalesce(temp_db: Database):
    with temp_db.connect() as conn:
        rows = conn.execute(
            """
            SELECT token_id, captured_at, top10_pct, has_futures, funding_rate
            FROM snapshots WHERE token_id = 1
            ORDER BY captured_at DESC LIMIT 1
            """
        ).fetchall()
        enriched = temp_db.enrich_table_rows(conn, rows)
    assert len(enriched) == 1
    assert enriched[0]["top10_change_24h"] == pytest.approx(5.0)
    assert enriched[0]["funding_rate"] == pytest.approx(-0.01)


def test_enrich_bulk_uses_batch_methods_not_per_row(temp_db: Database, monkeypatch):
    batch_top10_calls = 0
    batch_funding_calls = 0
    per_row_funding_calls = 0

    import db.enrichment as enrichment_mod

    orig_top10 = enrichment_mod.batch_top10_change_24h_map
    orig_funding = enrichment_mod.batch_previous_funding_fields_map

    def counting_top10(*args, **kwargs):
        nonlocal batch_top10_calls
        batch_top10_calls += 1
        return orig_top10(*args, **kwargs)

    def counting_funding(*args, **kwargs):
        nonlocal batch_funding_calls
        batch_funding_calls += 1
        return orig_funding(*args, **kwargs)

    def counting_per_row(*args, **kwargs):
        nonlocal per_row_funding_calls
        per_row_funding_calls += 1
        return temp_db.get_previous_funding_fields(*args, **kwargs)

    monkeypatch.setattr(enrichment_mod, "batch_top10_change_24h_map", counting_top10)
    monkeypatch.setattr(enrichment_mod, "batch_previous_funding_fields_map", counting_funding)
    monkeypatch.setattr(temp_db, "get_previous_funding_fields", counting_per_row)

    with temp_db.connect() as conn:
        rows = conn.execute(
            "SELECT token_id, captured_at, top10_pct, has_futures, funding_rate FROM snapshots"
        ).fetchall()
        temp_db.enrich_table_rows(conn, rows)

    assert batch_top10_calls == 1
    assert batch_funding_calls == 1
    assert per_row_funding_calls == 0

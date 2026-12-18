from __future__ import annotations

import sqlite3

import pytest

from collector.client import compute_open_interest_notional
from db.migrate import _migrate_oi_quantity_to_notional


def test_compute_open_interest_notional_multiplies_mark_price():
    assert compute_open_interest_notional(1000, 2.5) == 2500.0
    assert compute_open_interest_notional(None, 2.5) is None
    assert compute_open_interest_notional(1000, None) is None
    assert compute_open_interest_notional(1000, 0) is None
    assert compute_open_interest_notional(1000, -1) is None


def test_migrate_oi_quantity_to_notional_uses_snapshot_price():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE snapshots (
            id INTEGER PRIMARY KEY,
            price REAL,
            futures_open_interest REAL
        )
        """
    )
    conn.executemany(
        "INSERT INTO snapshots (price, futures_open_interest) VALUES (?, ?)",
        [(0.5, 1000.0), (None, 2000.0), (2.0, None)],
    )
    _migrate_oi_quantity_to_notional(conn)
    rows = conn.execute(
        "SELECT price, futures_open_interest FROM snapshots ORDER BY id"
    ).fetchall()
    assert float(rows[0]["futures_open_interest"]) == pytest.approx(500.0)
    assert float(rows[1]["futures_open_interest"]) == pytest.approx(2000.0)
    assert rows[2]["futures_open_interest"] is None

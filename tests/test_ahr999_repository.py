from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from db.models import Database
from db.repositories import ahr999 as ahr999_repo


@pytest.fixture
def ahr999_conn(tmp_path: Path) -> sqlite3.Connection:
    db = Database(tmp_path / "ahr999.db")
    db.init_schema()
    return sqlite3.connect(tmp_path / "ahr999.db")


def test_upsert_daily_and_latest(ahr999_conn: sqlite3.Connection):
    ahr999_conn.row_factory = sqlite3.Row
    ahr999_repo.upsert_daily(
        ahr999_conn,
        {
            "date": "2024-01-01",
            "btc_close": 42000.0,
            "btc_ma200": 40000.0,
            "btc_gma200": 39500.0,
            "growth_value": 10000.0,
            "ahr999": 1.1,
        },
    )
    ahr999_conn.commit()
    latest = ahr999_repo.get_latest_daily(ahr999_conn)
    assert latest["ahr999"] == pytest.approx(1.1)


def test_candidate_confirm_flow(ahr999_conn: sqlite3.Connection):
    ahr999_conn.row_factory = sqlite3.Row
    cid = ahr999_repo.upsert_candidate(
        ahr999_conn,
        {
            "date": "2024-06-01",
            "point_type": ahr999_repo.POINT_TYPE_LOW,
            "ahr999": 0.4,
            "btc_price": 67000,
            "score": 1.2,
            "reason": {"extreme": True, "kind": "local_min"},
        },
    )
    ahr999_repo.set_candidate_status(ahr999_conn, cid, ahr999_repo.CANDIDATE_CONFIRMED)
    ahr999_repo.insert_turning_point(
        ahr999_conn,
        {
            "date": "2024-06-01",
            "point_type": ahr999_repo.POINT_TYPE_LOW,
            "is_extreme": True,
            "ahr999": 0.4,
            "btc_price": 67000,
            "source": ahr999_repo.SOURCE_AUTO_CONFIRMED,
        },
    )
    ahr999_conn.commit()
    assert ahr999_repo.turning_point_exists(ahr999_conn, "2024-06-01")

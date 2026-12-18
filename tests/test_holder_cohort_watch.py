from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from collector.fetch_snapshots import build_snapshot
from db.models import Database
from db.repositories import notes as notes_repo
from db.repositories import watchlist as watchlist_repo
from db.timezone import now_datetime
from notes.reminder_parser import (
    KIND_METRIC_CHANGE,
    OP_CHANGE_ABS_GTE,
    OP_CHANGE_LTE,
    parse_note_to_reminder_drafts,
)
from collector.note_reminders import evaluate_reminder_condition


DYNAMIC_INFO_FIXTURE = {
    "price": "0.12",
    "holders": "2140",
    "top10HoldersPercentage": "85.05",
    "devHoldingPercent": "1.5",
    "smartMoneyHoldingPercent": "2.25",
    "kolHoldingPercent": "0.8",
    "proHoldingPercent": "0.4",
    "kolHolders": "3",
    "kycHolderCount": "375",
    "marketCap": "1000000",
    "fdv": "2000000",
    "liquidity": "50000",
    "volume24h": "12000",
    "percentChange24h": "1.2",
}


@pytest.fixture
def cohort_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "cohort.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (alpha_id, symbol, chain_id, contract_address, tier)
            VALUES ('TEST1', 'OPG', '56', '0xabc', 1)
            """
        )
    return db


def _token_id(db: Database) -> int:
    with db.connect() as conn:
        return int(conn.execute("SELECT id FROM tokens LIMIT 1").fetchone()["id"])


def test_build_snapshot_parses_cohort_fields():
    token_row = {
        "id": 1,
        "source_type": "alpha",
    }
    snap = build_snapshot(
        token_row,
        {},
        DYNAMIC_INFO_FIXTURE,
        has_futures=False,
        captured_at=now_datetime().isoformat(),
    )
    assert snap["smart_money_pct"] == pytest.approx(2.25)
    assert snap["kol_pct"] == pytest.approx(0.8)
    assert snap["pro_pct"] == pytest.approx(0.4)
    assert snap["dev_pct"] == pytest.approx(1.5)
    assert snap["kol_holders"] == 3
    assert snap["kyc_holder_count"] == 375


def test_parse_smart_money_abs_change():
    drafts = parse_note_to_reminder_drafts("聪明钱占比 2 小时内变化超过 0.5% 提醒")
    assert len(drafts) == 1
    c = drafts[0].condition
    assert c["kind"] == KIND_METRIC_CHANGE
    assert c["metric"] == "smart_money_pct"
    assert c["operator"] == OP_CHANGE_ABS_GTE
    assert c["threshold"] == pytest.approx(0.5)
    assert c["window_minutes"] == 120


def test_parse_kol_daily_down():
    drafts = parse_note_to_reminder_drafts("KOL占比单日下降 1%")
    assert len(drafts) == 1
    c = drafts[0].condition
    assert c["metric"] == "kol_pct"
    assert c["operator"] == OP_CHANGE_LTE
    assert c["threshold"] == pytest.approx(-1.0)
    assert c["window_minutes"] == 24 * 60


def test_smart_money_abs_change_triggers(cohort_db: Database):
    token_id = _token_id(cohort_db)
    now = now_datetime().replace(microsecond=0)
    old = (now - timedelta(hours=24, minutes=5)).isoformat()
    new = now.isoformat()
    with cohort_db.connect() as conn:
        for captured_at, value in ((old, 2.0), (new, 2.7)):
            conn.execute(
                """
                INSERT INTO snapshots (
                    token_id, captured_at, smart_money_pct, has_futures
                ) VALUES (?, ?, ?, 0)
                """,
                (token_id, captured_at, value),
            )
        rid = notes_repo.insert_reminder(
            conn,
            token_id=token_id,
            label="smart money",
            condition={
                "kind": KIND_METRIC_CHANGE,
                "metric": "smart_money_pct",
                "operator": OP_CHANGE_ABS_GTE,
                "threshold": 0.5,
                "window_minutes": 24 * 60,
            },
            status=notes_repo.REMINDER_STATUS_ACTIVE,
            cooldown_hours=0,
        )
        reminder = notes_repo.get_reminder_by_id(conn, rid)
        trigger = evaluate_reminder_condition(conn, reminder)
    assert trigger is not None
    assert trigger["delta_value"] == pytest.approx(0.7)


def test_watchlist_cohort_board_2h_delta(cohort_db: Database):
    token_id = _token_id(cohort_db)
    now = now_datetime().replace(microsecond=0)
    old = (now - timedelta(hours=2, minutes=5)).isoformat()
    new = now.isoformat()
    with cohort_db.connect() as conn:
        watchlist_repo.add_to_watchlist(conn, token_id)
        conn.execute(
            """
            INSERT INTO snapshots (
                token_id, captured_at, top10_pct, smart_money_pct, kol_pct, dev_pct, has_futures
            ) VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (token_id, old, 90.0, 1.0, 0.5, 2.0),
        )
        conn.execute(
            """
            INSERT INTO snapshots (
                token_id, captured_at, top10_pct, smart_money_pct, kol_pct, dev_pct, has_futures
            ) VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (token_id, new, 89.2, 1.8, 0.5, 2.0),
        )
        board = watchlist_repo.get_watchlist_cohort_board(conn)
    assert len(board) == 1
    row = board[0]
    assert row["smart_money_pct"] == pytest.approx(1.8)
    assert row["smart_money_pct_delta_2h"] == pytest.approx(0.8)
    assert row["top10_pct_delta_2h"] == pytest.approx(-0.8)
    assert row["has_cohort_data"] is True

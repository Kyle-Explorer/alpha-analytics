from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from datetime import timedelta

from collector.note_reminders import evaluate_note_reminders, evaluate_reminder_condition
from db.models import Database
from db.repositories import notes as notes_repo
from db.timezone import now_datetime, now_iso
from notes.reminder_parser import KIND_FUTURES_LISTED, KIND_METRIC_CHANGE, KIND_PRICE, KIND_SCHEDULED, OP_CHANGE_ABS_GTE


@pytest.fixture
def note_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "notes.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (alpha_id, symbol, chain_id, contract_address, tier)
            VALUES ('TEST1', 'OPG', '1', '0xabc', 1)
            """
        )
    return db


def _token_id(db: Database) -> int:
    with db.connect() as conn:
        row = conn.execute("SELECT id FROM tokens LIMIT 1").fetchone()
        return int(row["id"])


def _insert_snapshot(
    conn: sqlite3.Connection,
    token_id: int,
    captured_at: str,
    *,
    price: float | None = None,
    top10_pct: float | None = None,
    holders: int | None = None,
    has_futures: int = 0,
) -> None:
    conn.execute(
        """
        INSERT INTO snapshots (
            token_id, captured_at, price, top10_pct, holders, has_futures
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (token_id, captured_at, price, top10_pct, holders, has_futures),
    )


def _active_reminder(
    db: Database,
    *,
    condition: dict,
    trigger_mode: str = "recurring",
    cooldown_hours: float = 0,
    label: str = "test",
) -> dict:
    token_id = _token_id(db)
    with db.connect() as conn:
        rid = notes_repo.insert_reminder(
            conn,
            token_id=token_id,
            label=label,
            condition=condition,
            status=notes_repo.REMINDER_STATUS_ACTIVE,
            trigger_mode=trigger_mode,
            cooldown_hours=cooldown_hours,
        )
        return notes_repo.get_reminder_by_id(conn, rid)


def test_price_threshold_triggers(note_db: Database):
    token_id = _token_id(note_db)
    now = now_datetime().replace(microsecond=0)
    with note_db.connect() as conn:
        _insert_snapshot(conn, token_id, now.isoformat(), price=0.14)
    reminder = _active_reminder(
        note_db,
        condition={
            "kind": KIND_PRICE,
            "metric": "price",
            "operator": "lte",
            "threshold": 0.145,
        },
    )
    with note_db.connect() as conn:
        trigger = evaluate_reminder_condition(conn, reminder)
    assert trigger is not None
    assert trigger["current_value"] == pytest.approx(0.14)


def test_top10_change_triggers(note_db: Database):
    token_id = _token_id(note_db)
    now = now_datetime().replace(microsecond=0)
    old = (now - timedelta(hours=2, minutes=5)).isoformat()
    new = now.isoformat()
    with note_db.connect() as conn:
        _insert_snapshot(conn, token_id, old, top10_pct=91.0)
        _insert_snapshot(conn, token_id, new, top10_pct=90.3)
    reminder = _active_reminder(
        note_db,
        condition={
            "kind": KIND_METRIC_CHANGE,
            "metric": "top10_pct",
            "operator": "change_lte",
            "threshold": -0.5,
            "window_minutes": 120,
        },
    )
    with note_db.connect() as conn:
        trigger = evaluate_reminder_condition(conn, reminder)
    assert trigger is not None
    assert trigger["delta_value"] == pytest.approx(-0.7)


def test_top10_abs_change_triggers_both_directions(note_db: Database):
    token_id = _token_id(note_db)
    now = now_datetime().replace(microsecond=0)
    old = (now - timedelta(hours=24, minutes=5)).isoformat()
    new = now.isoformat()
    reminder_kwargs = dict(
        condition={
            "kind": KIND_METRIC_CHANGE,
            "metric": "top10_pct",
            "operator": OP_CHANGE_ABS_GTE,
            "threshold": 0.5,
            "window_minutes": 24 * 60,
        },
    )
    with note_db.connect() as conn:
        _insert_snapshot(conn, token_id, old, top10_pct=91.0)
        _insert_snapshot(conn, token_id, new, top10_pct=91.7)
    reminder = _active_reminder(note_db, **reminder_kwargs)
    with note_db.connect() as conn:
        trigger = evaluate_reminder_condition(conn, reminder)
    assert trigger is not None
    assert trigger["delta_value"] == pytest.approx(0.7)

    token_id = _token_id(note_db)
    with note_db.connect() as conn:
        conn.execute("DELETE FROM snapshots WHERE token_id = ?", (token_id,))
        conn.execute("DELETE FROM note_reminders WHERE token_id = ?", (token_id,))
        _insert_snapshot(conn, token_id, old, top10_pct=91.0)
        _insert_snapshot(conn, token_id, new, top10_pct=90.3)
    reminder = _active_reminder(note_db, **reminder_kwargs)
    with note_db.connect() as conn:
        trigger = evaluate_reminder_condition(conn, reminder)
    assert trigger is not None
    assert trigger["delta_value"] == pytest.approx(-0.7)


def test_top10_abs_change_below_threshold_does_not_trigger(note_db: Database):
    token_id = _token_id(note_db)
    now = now_datetime().replace(microsecond=0)
    old = (now - timedelta(hours=24, minutes=5)).isoformat()
    new = now.isoformat()
    with note_db.connect() as conn:
        _insert_snapshot(conn, token_id, old, top10_pct=91.0)
        _insert_snapshot(conn, token_id, new, top10_pct=91.2)
    reminder = _active_reminder(
        note_db,
        condition={
            "kind": KIND_METRIC_CHANGE,
            "metric": "top10_pct",
            "operator": OP_CHANGE_ABS_GTE,
            "threshold": 0.5,
            "window_minutes": 24 * 60,
        },
    )
    with note_db.connect() as conn:
        assert evaluate_reminder_condition(conn, reminder) is None


def test_missing_baseline_does_not_trigger(note_db: Database):
    token_id = _token_id(note_db)
    now = now_datetime().replace(microsecond=0)
    with note_db.connect() as conn:
        _insert_snapshot(conn, token_id, now.isoformat(), top10_pct=90.0)
    reminder = _active_reminder(
        note_db,
        condition={
            "kind": KIND_METRIC_CHANGE,
            "metric": "top10_pct",
            "operator": "change_lte",
            "threshold": -0.5,
            "window_minutes": 120,
        },
    )
    with note_db.connect() as conn:
        assert evaluate_reminder_condition(conn, reminder) is None


def test_scheduled_triggers_when_due(note_db: Database):
    past = now_datetime().replace(microsecond=0).isoformat()
    reminder = _active_reminder(
        note_db,
        condition={"kind": KIND_SCHEDULED, "scheduled_at": past},
        trigger_mode="once",
    )
    with note_db.connect() as conn:
        trigger = evaluate_reminder_condition(conn, reminder)
    assert trigger is not None


@patch("collector.note_reminders.send_email_alert", return_value=True)
def test_evaluate_sends_email_and_completes_once(
    mock_send, note_db: Database, tmp_path: Path
):
    token_id = _token_id(note_db)
    with note_db.connect() as conn:
        _insert_snapshot(conn, token_id, now_iso(), price=0.14)
        notes_repo.insert_reminder(
            conn,
            token_id=token_id,
            label="price lte",
            condition={
                "kind": KIND_PRICE,
                "metric": "price",
                "operator": "lte",
                "threshold": 0.145,
            },
            status=notes_repo.REMINDER_STATUS_ACTIVE,
            trigger_mode=notes_repo.TRIGGER_MODE_ONCE,
            cooldown_hours=0,
        )

    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        f"""
database:
  path: {note_db.db_path}
note_reminders:
  enabled: true
  max_emails_per_cycle: 5
alerts:
  email:
    smtp_host: smtp.example.com
    username: u
    password: p
    to_addrs: [a@example.com]
""".strip(),
        encoding="utf-8",
    )

    stats = evaluate_note_reminders(cfg)
    assert stats["triggered"] == 1
    assert stats["emailed"] == 1
    mock_send.assert_called_once()

    with note_db.connect() as conn:
        rows = conn.execute(
            "SELECT status FROM note_reminders WHERE token_id = ?",
            (token_id,),
        ).fetchall()
    assert rows[0]["status"] == notes_repo.REMINDER_STATUS_COMPLETED


@patch("collector.note_reminders.send_email_alert", return_value=True)
def test_cooldown_suppresses_repeat(mock_send, note_db: Database, tmp_path: Path):
    token_id = _token_id(note_db)
    with note_db.connect() as conn:
        _insert_snapshot(conn, token_id, now_iso(), price=0.14)
        rid = notes_repo.insert_reminder(
            conn,
            token_id=token_id,
            label="price lte",
            condition={
                "kind": KIND_PRICE,
                "metric": "price",
                "operator": "lte",
                "threshold": 0.145,
            },
            status=notes_repo.REMINDER_STATUS_ACTIVE,
            trigger_mode=notes_repo.TRIGGER_MODE_RECURRING,
            cooldown_hours=12,
        )
        notes_repo.mark_reminder_triggered(conn, rid)

    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        f"""
database:
  path: {note_db.db_path}
note_reminders:
  enabled: true
alerts:
  email:
    smtp_host: smtp.example.com
    username: u
    password: p
    to_addrs: [a@example.com]
""".strip(),
        encoding="utf-8",
    )

    stats = evaluate_note_reminders(cfg)
    assert stats["triggered"] == 0
    mock_send.assert_not_called()


def test_unarchive_note_makes_it_visible_again(note_db: Database):
    token_id = _token_id(note_db)
    with note_db.connect() as conn:
        nid = notes_repo.insert_note(conn, token_id, "2小时内前十占比变化超过0.5%提醒我看看")
        notes_repo.archive_note(conn, nid)
        visible = notes_repo.get_notes_for_token(conn, token_id)
        assert visible == []
        archived = notes_repo.get_notes_for_token(conn, token_id, include_archived=True)
        assert len(archived) == 1
        assert archived[0]["status"] == notes_repo.NOTE_STATUS_ARCHIVED
        notes_repo.unarchive_note(conn, nid)
        restored = notes_repo.get_notes_for_token(conn, token_id)
        assert len(restored) == 1
        assert restored[0]["body"].startswith("2小时内前十占比")


def test_futures_listed_triggers_on_snapshot_transition(note_db: Database):
    token_id = _token_id(note_db)
    now = now_datetime().replace(microsecond=0)
    before = (now - timedelta(hours=2)).isoformat()
    after = (now + timedelta(minutes=5)).isoformat()
    reminder = _active_reminder(
        note_db,
        condition={"kind": KIND_FUTURES_LISTED},
        trigger_mode="once",
    )
    with note_db.connect() as conn:
        conn.execute(
            "UPDATE note_reminders SET created_at = ? WHERE id = ?",
            (now.isoformat(), reminder["id"]),
        )
        reminder = notes_repo.get_reminder_by_id(conn, int(reminder["id"]))
        _insert_snapshot(conn, token_id, before, has_futures=0)
        _insert_snapshot(conn, token_id, after, has_futures=1)
        trigger = evaluate_reminder_condition(conn, reminder)
    assert trigger is not None
    assert trigger["captured_at"] == after


def test_futures_listed_does_not_trigger_if_already_listed(note_db: Database):
    token_id = _token_id(note_db)
    now = now_datetime().replace(microsecond=0)
    before = (now - timedelta(hours=2)).isoformat()
    reminder = _active_reminder(
        note_db,
        condition={"kind": KIND_FUTURES_LISTED},
        trigger_mode="once",
    )
    with note_db.connect() as conn:
        conn.execute(
            "UPDATE note_reminders SET created_at = ? WHERE id = ?",
            (now.isoformat(), reminder["id"]),
        )
        reminder = notes_repo.get_reminder_by_id(conn, int(reminder["id"]))
        _insert_snapshot(conn, token_id, before, has_futures=1)
        assert evaluate_reminder_condition(conn, reminder) is None


def test_futures_listed_triggers_on_event_after_created(note_db: Database):
    token_id = _token_id(note_db)
    now = now_datetime().replace(microsecond=0)
    reminder = _active_reminder(
        note_db,
        condition={"kind": KIND_FUTURES_LISTED},
        trigger_mode="once",
    )
    event_time = (now + timedelta(minutes=1)).isoformat()
    with note_db.connect() as conn:
        conn.execute(
            "UPDATE note_reminders SET created_at = ? WHERE id = ?",
            (now.isoformat(), reminder["id"]),
        )
        reminder = notes_repo.get_reminder_by_id(conn, int(reminder["id"]))
        conn.execute(
            """
            INSERT INTO events (token_id, event_type, event_time, title, source)
            VALUES (?, 'futures_listed', ?, '上合约', 'auto')
            """,
            (token_id, event_time),
        )
        trigger = evaluate_reminder_condition(conn, reminder)
    assert trigger is not None
    assert trigger["captured_at"] == event_time

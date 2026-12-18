from __future__ import annotations

import json
import sqlite3
from typing import Any

from db.timezone import now_iso

NOTE_STATUS_ACTIVE = "active"
NOTE_STATUS_ARCHIVED = "archived"

REMINDER_STATUS_DRAFT = "draft"
REMINDER_STATUS_ACTIVE = "active"
REMINDER_STATUS_PAUSED = "paused"
REMINDER_STATUS_COMPLETED = "completed"

TRIGGER_MODE_ONCE = "once"
TRIGGER_MODE_RECURRING = "recurring"


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    if item.get("condition_json"):
        try:
            item["condition"] = json.loads(item["condition_json"])
        except json.JSONDecodeError:
            item["condition"] = {}
    return item


def insert_note(conn: sqlite3.Connection, token_id: int, body: str) -> int:
    ts = now_iso()
    cur = conn.execute(
        """
        INSERT INTO token_notes (token_id, body, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (token_id, body.strip(), NOTE_STATUS_ACTIVE, ts, ts),
    )
    return int(cur.lastrowid)


def get_notes_for_token(
    conn: sqlite3.Connection,
    token_id: int,
    *,
    limit: int = 50,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    if include_archived:
        rows = conn.execute(
            """
            SELECT * FROM token_notes
            WHERE token_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (token_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM token_notes
            WHERE token_id = ? AND status = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (token_id, NOTE_STATUS_ACTIVE, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def get_note_by_id(conn: sqlite3.Connection, note_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM token_notes WHERE id = ?", (note_id,)).fetchone()
    return dict(row) if row else None


def archive_note(conn: sqlite3.Connection, note_id: int) -> None:
    conn.execute(
        """
        UPDATE token_notes SET status = ?, updated_at = ?
        WHERE id = ?
        """,
        (NOTE_STATUS_ARCHIVED, now_iso(), note_id),
    )


def unarchive_note(conn: sqlite3.Connection, note_id: int) -> None:
    conn.execute(
        """
        UPDATE token_notes SET status = ?, updated_at = ?
        WHERE id = ?
        """,
        (NOTE_STATUS_ACTIVE, now_iso(), note_id),
    )


def insert_reminder(
    conn: sqlite3.Connection,
    *,
    token_id: int,
    label: str,
    condition: dict[str, Any],
    note_id: int | None = None,
    status: str = REMINDER_STATUS_DRAFT,
    trigger_mode: str = TRIGGER_MODE_RECURRING,
    cooldown_hours: float = 12.0,
) -> int:
    ts = now_iso()
    cur = conn.execute(
        """
        INSERT INTO note_reminders (
            note_id, token_id, label, condition_json, status,
            trigger_mode, cooldown_hours, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            note_id,
            token_id,
            label,
            json.dumps(condition, ensure_ascii=False),
            status,
            trigger_mode,
            float(cooldown_hours),
            ts,
            ts,
        ),
    )
    return int(cur.lastrowid)


def update_reminder(
    conn: sqlite3.Connection,
    reminder_id: int,
    *,
    label: str | None = None,
    condition: dict[str, Any] | None = None,
    status: str | None = None,
    trigger_mode: str | None = None,
    cooldown_hours: float | None = None,
) -> None:
    fields: list[str] = ["updated_at = ?"]
    values: list[Any] = [now_iso()]
    if label is not None:
        fields.append("label = ?")
        values.append(label)
    if condition is not None:
        fields.append("condition_json = ?")
        values.append(json.dumps(condition, ensure_ascii=False))
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if trigger_mode is not None:
        fields.append("trigger_mode = ?")
        values.append(trigger_mode)
    if cooldown_hours is not None:
        fields.append("cooldown_hours = ?")
        values.append(float(cooldown_hours))
    values.append(reminder_id)
    conn.execute(
        f"UPDATE note_reminders SET {', '.join(fields)} WHERE id = ?",
        values,
    )


def set_reminder_status(conn: sqlite3.Connection, reminder_id: int, status: str) -> None:
    extra = ""
    values: list[Any] = [status, now_iso()]
    if status == REMINDER_STATUS_COMPLETED:
        extra = ", completed_at = ?"
        values.insert(1, now_iso())
    values.append(reminder_id)
    conn.execute(
        f"UPDATE note_reminders SET status = ?, updated_at = ?{extra} WHERE id = ?",
        values,
    )


def mark_reminder_triggered(conn: sqlite3.Connection, reminder_id: int) -> None:
    conn.execute(
        """
        UPDATE note_reminders SET last_triggered_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (now_iso(), now_iso(), reminder_id),
    )


def delete_reminder(conn: sqlite3.Connection, reminder_id: int) -> None:
    conn.execute("DELETE FROM note_reminders WHERE id = ?", (reminder_id,))


def get_reminder_by_id(conn: sqlite3.Connection, reminder_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM note_reminders WHERE id = ?", (reminder_id,)).fetchone()
    return _row_to_dict(row)


def get_reminders_for_token(
    conn: sqlite3.Connection,
    token_id: int,
    *,
    include_completed: bool = False,
) -> list[dict[str, Any]]:
    if include_completed:
        rows = conn.execute(
            """
            SELECT r.*, n.body AS note_body
            FROM note_reminders r
            LEFT JOIN token_notes n ON n.id = r.note_id
            WHERE r.token_id = ?
            ORDER BY r.created_at DESC
            """,
            (token_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT r.*, n.body AS note_body
            FROM note_reminders r
            LEFT JOIN token_notes n ON n.id = r.note_id
            WHERE r.token_id = ? AND r.status != ?
            ORDER BY r.created_at DESC
            """,
            (token_id, REMINDER_STATUS_COMPLETED),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def get_active_reminders(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT r.*, n.body AS note_body, t.symbol
        FROM note_reminders r
        JOIN tokens t ON t.id = r.token_id
        LEFT JOIN token_notes n ON n.id = r.note_id
        WHERE r.status = ?
        ORDER BY r.token_id, r.id
        """,
        (REMINDER_STATUS_ACTIVE,),
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def insert_reminder_event(
    conn: sqlite3.Connection,
    *,
    reminder_id: int,
    token_id: int,
    current_value: float | None,
    baseline_value: float | None,
    delta_value: float | None,
    email_sent: bool,
    details: dict[str, Any] | None = None,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO note_reminder_events (
            reminder_id, token_id, triggered_at,
            current_value, baseline_value, delta_value,
            email_sent, details_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            reminder_id,
            token_id,
            now_iso(),
            current_value,
            baseline_value,
            delta_value,
            1 if email_sent else 0,
            json.dumps(details, ensure_ascii=False) if details else None,
        ),
    )
    return int(cur.lastrowid)


def get_metric_at_or_before(
    conn: sqlite3.Connection,
    token_id: int,
    metric: str,
    cutoff_at: str,
) -> dict[str, Any] | None:
    allowed = {"price", "top10_pct", "holders", "smart_money_pct", "kol_pct", "dev_pct"}
    if metric not in allowed:
        return None
    row = conn.execute(
        f"""
        SELECT captured_at, {metric} AS value
        FROM snapshots
        WHERE token_id = ?
          AND captured_at <= ?
          AND {metric} IS NOT NULL
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (token_id, cutoff_at),
    ).fetchone()
    return dict(row) if row else None


def get_latest_metric(
    conn: sqlite3.Connection,
    token_id: int,
    metric: str,
) -> dict[str, Any] | None:
    allowed = {"price", "top10_pct", "holders", "smart_money_pct", "kol_pct", "dev_pct"}
    if metric not in allowed:
        return None
    row = conn.execute(
        f"""
        SELECT captured_at, {metric} AS value
        FROM snapshots
        WHERE token_id = ?
          AND {metric} IS NOT NULL
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    return dict(row) if row else None

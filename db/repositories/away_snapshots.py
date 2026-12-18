from __future__ import annotations

import json
import sqlite3
from typing import Any

from db.timezone import now_datetime, now_iso

STATUS_PENDING = "pending"
STATUS_COMPLETE = "complete"
STATUS_PARTIAL_FAILED = "partial_failed"

VALID_STATUSES = {STATUS_PENDING, STATUS_COMPLETE, STATUS_PARTIAL_FAILED}


def _timestamp(now=None) -> str:
    current = now or now_datetime()
    if hasattr(current, "replace"):
        try:
            return current.replace(microsecond=0).isoformat()
        except TypeError:
            pass
    return now_iso()


def _loads_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return value if isinstance(value, list) else []


def _loads_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def row_to_run(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    item["expected_tokens"] = _loads_list(item.pop("expected_json", None))
    item["delivered_token_ids"] = [
        int(token_id) for token_id in _loads_list(item.pop("delivered_json", None))
    ]
    failed = _loads_dict(item.pop("failed_json", None))
    item["failed"] = {str(key): str(value) for key, value in failed.items()}
    item["message_ids"] = [str(mid) for mid in _loads_list(item.pop("message_ids_json", None)) if mid]
    return item


def get_run(conn: sqlite3.Connection, slot_key: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM away_snapshot_runs WHERE slot_key = ?",
        (slot_key,),
    ).fetchone()
    return row_to_run(row)


def list_runs(
    conn: sqlite3.Connection,
    *,
    statuses: list[str] | None = None,
) -> list[dict[str, Any]]:
    if statuses:
        placeholders = ",".join("?" for _ in statuses)
        rows = conn.execute(
            f"""
            SELECT * FROM away_snapshot_runs
            WHERE status IN ({placeholders})
            ORDER BY created_at ASC
            """,
            tuple(statuses),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM away_snapshot_runs ORDER BY created_at ASC"
        ).fetchall()
    return [run for row in rows if (run := row_to_run(row))]


def create_run(
    conn: sqlite3.Connection,
    *,
    slot_key: str,
    expected_tokens: list[dict[str, Any]],
    output_dir: str,
    now=None,
) -> dict[str, Any]:
    existing = get_run(conn, slot_key)
    if existing:
        return existing
    ts = _timestamp(now)
    conn.execute(
        """
        INSERT INTO away_snapshot_runs (
            slot_key, status, expected_count, expected_json, delivered_json,
            failed_json, attempt_count, attachment_count, attachment_bytes,
            last_smtp_at, last_message_id, last_error, output_dir,
            message_ids_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, NULL, NULL, NULL, ?, ?, ?, ?)
        """,
        (
            slot_key,
            STATUS_PENDING,
            len(expected_tokens),
            json.dumps(expected_tokens, ensure_ascii=False),
            "[]",
            "{}",
            output_dir,
            "[]",
            ts,
            ts,
        ),
    )
    run = get_run(conn, slot_key)
    assert run is not None
    return run


def update_run(
    conn: sqlite3.Connection,
    slot_key: str,
    *,
    status: str,
    delivered_token_ids: list[int],
    failed: dict[str, str],
    attempt_count: int,
    attachment_count: int,
    attachment_bytes: int,
    last_smtp_at: str | None,
    last_message_id: str | None,
    last_error: str | None,
    output_dir: str | None,
    message_ids: list[str],
    now=None,
) -> dict[str, Any]:
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid away snapshot status: {status}")
    ts = _timestamp(now)
    conn.execute(
        """
        UPDATE away_snapshot_runs
        SET status = ?,
            delivered_json = ?,
            failed_json = ?,
            attempt_count = ?,
            attachment_count = ?,
            attachment_bytes = ?,
            last_smtp_at = ?,
            last_message_id = ?,
            last_error = ?,
            output_dir = ?,
            message_ids_json = ?,
            updated_at = ?
        WHERE slot_key = ?
        """,
        (
            status,
            json.dumps([int(token_id) for token_id in delivered_token_ids], ensure_ascii=False),
            json.dumps(failed, ensure_ascii=False),
            int(attempt_count),
            int(attachment_count),
            int(attachment_bytes),
            last_smtp_at,
            last_message_id,
            last_error,
            output_dir,
            json.dumps(message_ids, ensure_ascii=False),
            ts,
            slot_key,
        ),
    )
    run = get_run(conn, slot_key)
    assert run is not None
    return run

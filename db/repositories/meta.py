from __future__ import annotations

import json
import sqlite3
from typing import Any

from db.timezone import now_iso

def get_meta(conn: sqlite3.Connection, key: str):
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None

def set_meta(conn: sqlite3.Connection, key: str, value: str):
    conn.execute(
        """
        INSERT INTO app_meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )

def get_json_meta(conn: sqlite3.Connection, key: str):
    raw = get_meta(conn, key)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None

def set_json_meta(conn: sqlite3.Connection, key: str, value: dict[str, Any]):
    set_meta(conn, key, json.dumps(value, ensure_ascii=False))

def ensure_bootstrap_started(conn: sqlite3.Connection):
    existing = get_meta(conn, "bootstrap_started_at")
    if existing:
        return existing
    now = now_iso()
    set_meta(conn, "bootstrap_started_at", now)
    return now

def set_listing_date_if_empty(conn: sqlite3.Connection,
        token_id: int,
        field: str,
        iso_ts: str | None,):
    if not iso_ts or field not in ("alpha_listed_at", "spot_listed_at", "futures_listed_at"):
        return
    conn.execute(
        f"""
        UPDATE tokens SET {field} = ?
        WHERE id = ? AND ({field} IS NULL OR {field} = '')
        """,
        (iso_ts, token_id),
    )

def backfill_listing_dates_from_snapshots(conn: sqlite3.Connection):
    """Fill spot/futures listed dates from earliest positive snapshots."""
    for field, snap_col in (
        ("spot_listed_at", "listing_cex"),
        ("futures_listed_at", "has_futures"),
    ):
        rows = conn.execute(
            f"""
            SELECT t.id, MIN(s.captured_at) AS first_at
            FROM tokens t
            JOIN snapshots s ON s.token_id = t.id
            WHERE s.{snap_col} = 1
              AND ('{snap_col}' != 'has_futures' OR COALESCE(s.snapshot_source, 'live') != 'live_no_futures_catalog')
              AND (t.{field} IS NULL OR t.{field} = '')
            GROUP BY t.id
            """
        ).fetchall()
        for row in rows:
            if row["first_at"]:
                set_listing_date_if_empty(conn, int(row["id"]), field, row["first_at"])

def cleanup_spurious_futures_listed_events(conn: sqlite3.Connection):
    """Remove futures_listed events where token already had has_futures=1 before event."""
    cur = conn.execute(
        """
        DELETE FROM events
        WHERE event_type = 'futures_listed'
          AND id IN (
            SELECT e.id FROM events e
            WHERE e.event_type = 'futures_listed'
              AND EXISTS (
                SELECT 1 FROM snapshots s
                WHERE s.token_id = e.token_id
                  AND s.captured_at < e.event_time
                  AND s.has_futures = 1
              )
          )
        """
    )
    return cur.rowcount


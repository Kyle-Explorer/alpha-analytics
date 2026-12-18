from __future__ import annotations

import json
import sqlite3
from typing import Any

from db.timezone import cutoff_iso

def insert_event(conn: sqlite3.Connection, event: dict[str, Any]):
    metadata = event.get("metadata")
    conn.execute(
        """
        INSERT INTO events (token_id, event_type, event_time, title, source, metadata_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            event["token_id"],
            event["event_type"],
            event["event_time"],
            event["title"],
            event.get("source", "auto"),
            json.dumps(metadata, ensure_ascii=False) if metadata else None,
        ),
    )

def event_exists_recent(conn: sqlite3.Connection,
        token_id: int,
        event_type: str,
        hours: int = 24,):
    cutoff = cutoff_iso(hours=hours)
    row = conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ? AND event_type = ?
          AND event_time >= ?
        LIMIT 1
        """,
        (token_id, event_type, cutoff),
    ).fetchone()
    return row is not None

def get_events_for_token(conn: sqlite3.Connection, token_id: int, limit: int = 100):
    return conn.execute(
        """
        SELECT * FROM events
        WHERE token_id = ?
        ORDER BY event_time DESC
        LIMIT ?
        """,
        (token_id, limit),
    ).fetchall()


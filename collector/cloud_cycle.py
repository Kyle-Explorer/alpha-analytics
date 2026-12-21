"""Admission control for Actions and an optional, intermittently awake Mac."""

from __future__ import annotations

import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from db.backends import write_deadline
from db.timezone import now_datetime, parse_ts

LEASE = "cloud_collector_lease"
LAST_CAPTURE = "cloud_collector_capture_at"
QUALITY = "cloud_collector_quality"
# Longer than the Actions job timeout. Never hold a database transaction over HTTP.
LEASE_SECONDS = 45 * 60


def report(message: str, *, warning: bool = False) -> None:
    print(("::warning::" if warning else "") + message, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as f:
            print(f"- {message}", file=f)


@contextmanager
def collection_slot(db, *, backup: bool):
    """A single conditional write arbitrates across machines. Expire after a crash."""
    owner = uuid.uuid4().hex
    started = time.time()
    with db.connect() as conn:
        acquired = conn.execute(
            """
            INSERT INTO app_meta(key, value)
            VALUES (?, (CAST(strftime('%s','now') AS INTEGER) + ?) || ':' || ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            WHERE CAST(app_meta.value AS INTEGER) <= CAST(strftime('%s','now') AS INTEGER)
            RETURNING value
            """,
            (LEASE, LEASE_SECONDS, owner),
        ).fetchone()
    if not acquired:
        report("Skipped collection: another collector holds the lease.")
        yield False
        return

    try:
        # Refuse writes after sleep, before a replacement can take over.
        with write_deadline(started + LEASE_SECONDS - 60):
            with db.connect() as conn:
                last = parse_ts(db.get_meta(conn, LAST_CAPTURE))
            minimum = 35 if backup else 25
            if last and (now_datetime() - last).total_seconds() < minimum * 60:
                report(f"Skipped collection: successful capture at {last.isoformat()} is recent.")
                yield False
            else:
                yield True
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM app_meta WHERE key = ? AND value = ?", (LEASE, acquired[0]))

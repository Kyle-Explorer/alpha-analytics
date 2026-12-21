"""Admission control for Actions and an optional, intermittently awake Mac."""

from __future__ import annotations

import os
import time
import uuid
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from db.backends import write_deadline
from db.timezone import now_datetime, parse_ts

LEASE = "cloud_collector_lease"
LAST_CAPTURE = "cloud_collector_capture_at"
QUALITY = "cloud_collector_quality"
LAST_REPAIR = "cloud_repair_capture_at"
REPAIR_QUALITY = "cloud_repair_quality"
REPAIR = "repair"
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
                repair = False
                if backup and last and (now_datetime() - last).total_seconds() < 35 * 60:
                    stats = db.get_json_meta(conn, QUALITY) or {}
                    coverage = stats.get("coverage", {})
                    gaps = (stats.get("deferred_spot") or coverage.get("unknown")
                            or coverage.get("complete_core", 0) < coverage.get("contracts", 0)
                            or coverage.get("futures_ls_position_ratio", 0) < coverage.get("contracts", 0))
                    attempted = parse_ts(db.get_meta(conn, "cloud_repair_attempt_at"))
                    repair = (gaps and (not attempted or attempted < last)
                              and now_datetime() - last >= timedelta(seconds=1))
                    if repair:
                        db.set_meta(conn, "cloud_repair_attempt_at", now_datetime().isoformat())
            minimum = 35 if backup else 25
            if repair:
                yield REPAIR
            elif last and (now_datetime() - last).total_seconds() < minimum * 60:
                report(f"Skipped collection: successful capture at {last.isoformat()} is recent.")
                yield False
            else:
                yield True
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM app_meta WHERE key = ? AND value = ?", (LEASE, acquired[0]))

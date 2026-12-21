from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.log import get_logger
from db.models import get_db, load_config
from db.timezone import cutoff_iso
from events.detectors import EVENT_DETECTORS, DetectionContext

logger = get_logger("detect_changes")


def get_recent_snapshots(conn, token_id: int, limit: int = 50) -> list:
    return conn.execute(
        """
        SELECT * FROM snapshots
        WHERE token_id = ?
        ORDER BY captured_at DESC
        LIMIT ?
        """,
        (token_id, limit),
    ).fetchall()


def get_snapshots_since(conn, token_id: int, days: int = 7) -> list:
    since = cutoff_iso(days=days)
    return conn.execute(
        """
        SELECT * FROM snapshots
        WHERE token_id = ?
          AND captured_at >= ?
        ORDER BY captured_at ASC
        """,
        (token_id, since),
    ).fetchall()


def detect_for_token(db, conn, token_row, strategy: dict[str, Any]) -> list[str]:
    token_id = token_row["id"]
    snapshots = get_recent_snapshots(conn, token_id, limit=50)
    if len(snapshots) < 2:
        return []

    return detect_from_history(
        db, conn, token_row, strategy, snapshots[0], snapshots[1],
        get_snapshots_since(conn, token_id, days=7),
    )


def detect_from_history(db, conn, token_row, strategy, latest, previous, week_snaps) -> list[str]:
    ctx = DetectionContext(
        db=db,
        conn=conn,
        token_row=token_row,
        strategy=strategy,
        latest=latest,
        previous=previous,
        week_snaps=week_snaps,
        symbol=token_row["symbol"],
        token_id=token_row["id"],
    )
    detected: list[str] = []
    for detector in EVENT_DETECTORS:
        try:
            detected.extend(detector(ctx))
        except Exception as exc:
            logger.warning(
                "Detector %s failed for %s: %s",
                getattr(detector, "__name__", detector),
                token_row["symbol"],
                exc,
            )
    return detected


def run_event_detection(config_path: Path | None = None) -> int:
    config = load_config(config_path)
    db = get_db(config)
    strategy = config.get("strategy", {})
    total = 0

    with db.connect() as conn:
        from collector.daily_report_validation import (
            purge_invalid_futures_listed_events,
            purge_invalid_spot_listed_events,
        )

        removed_spot = purge_invalid_spot_listed_events(conn)
        if removed_spot:
            logger.info("Purged %s invalid spot_listed events.", removed_spot)
        removed_futures = purge_invalid_futures_listed_events(conn)
        if removed_futures:
            logger.info("Purged %s invalid futures_listed events.", removed_futures)
        tokens = db.get_tokens(conn)
        for token in tokens:
            try:
                events = detect_for_token(db, conn, token, strategy)
            except Exception as exc:
                logger.warning("Event detection failed for %s: %s", token["symbol"], exc)
                continue
            total += len(events)
        db.backfill_listing_dates_from_snapshots(conn)

    logger.info("Detected %s new events.", total)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description="Detect events from snapshot diffs")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    run_event_detection(args.config)


if __name__ == "__main__":
    main()

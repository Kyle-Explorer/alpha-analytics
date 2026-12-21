#!/usr/bin/env python3
"""Run collector scheduler cycle once or in a loop."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.alerts import record_collector_failure, record_collector_success
from collector.cloud_cycle import (
    LAST_CAPTURE, LAST_REPAIR, QUALITY, REPAIR, REPAIR_QUALITY, collection_slot, report,
)
from collector.heartbeat import ping
from collector.fetch_snapshots import fetch_snapshots
from collector.log import get_logger
from collector.tier_manager import scheduler_interval_minutes as resolve_scheduler_interval_minutes
from db.models import get_db, is_serverless_mode, load_config
from db.timezone import now_iso

logger = get_logger("scheduler")

# Short sleeps so Mac sleep/wake cannot leave a long wall-clock wait forever.
_WAKE_POLL_SECONDS = 30
_running = True


class CollectionAborted(RuntimeError):
    pass


def run_collection_cycle(config_path: Path | None = None) -> int:
    """Run one full collection cycle; record health metadata. Returns snapshot count."""
    config = load_config(config_path)
    if not is_serverless_mode(config):
        return _run_cycle(config_path, cloud=False)
    db = get_db(config)
    backup = os.environ.get("ALPHA_MAC_BACKUP") == "1"
    with collection_slot(db, backup=backup) as admitted:
        if not admitted:
            return 0
        return _run_cycle(config_path, cloud=True, repair=admitted == REPAIR)


def _run_cycle(config_path: Path | None, *, cloud: bool, repair: bool = False) -> int:
    t0 = time.monotonic()
    logger.info("Cycle start %s", now_iso())
    stats = {}
    try:
        count = fetch_snapshots(config_path, skip_events=cloud, stats_out=stats, repair=repair)
        elapsed = time.monotonic() - t0
        if cloud:
            coverage = stats["coverage"]
            report(f"{'Mac repair' if repair else 'Collection'}: captured {count}/{stats['due']} in {elapsed:.1f}s at {stats['captured_at']}. "
                   f"Errors {stats['errors']}, spot deferred {stats['deferred_spot']}, "
                   f"budget deferred {stats['deferred_budget']}, "
                   f"futures catalog available {stats['futures_ok']}.",
                   warning=stats["degraded"])
            report(f"Futures coverage {coverage}, Coinalyze errors {stats['fallback_errors']}, "
                   f"skipped quota units {stats['fallback_limited']}.")
            if repair:
                db = get_db(load_config(config_path))
                with db.connect() as conn:
                    db.set_json_meta(conn, REPAIR_QUALITY, stats)
                    if count and not stats["abort"]:
                        db.set_meta(conn, LAST_REPAIR, stats["captured_at"])
                if stats["abort"]:
                    raise CollectionAborted(stats["abort"])
                return count
        if stats["abort"] and (cloud or not count):
            # fetch_snapshots recorded this specific abort. Do not overwrite it.
            logger.warning("Aborted: %s, captured=%s", stats["abort"], count)
            if cloud:
                raise CollectionAborted(stats["abort"])
            return count
        if not count:
            if not stats["due"] and not stats["deferred_spot"]:
                logger.info("Nothing due; leaving success timestamp unchanged")
                return 0
            raise RuntimeError("No snapshots captured for due tokens")
        if cloud:
            db = get_db(load_config(config_path))
            with db.connect() as conn:
                db.set_json_meta(conn, QUALITY, stats)
                db.set_meta(conn, LAST_CAPTURE, stats["captured_at"])
        record_collector_success(config_path)
        if cloud:
            ping("CAPTURE")
            if (coverage.get("complete_core", 0) and not stats["errors"]
                    and not stats["deferred_budget"]
                    and coverage["complete_core"] >= 0.8 * coverage["contracts"]):
                ping("FUTURES")
        logger.info("Cycle done captured=%s elapsed=%.1fs", count, elapsed)
        return count
    except CollectionAborted:
        raise
    except Exception as exc:
        if not repair:
            record_collector_failure(exc, config_path)
        logger.error("Cycle failed after %.1fs: %s", time.monotonic() - t0, exc)
        traceback.print_exc()
        raise


def run_once(config_path: Path | None = None) -> None:
    run_collection_cycle(config_path)


def _sleep_until(deadline: float) -> None:
    """Sleep until wall-clock deadline in short chunks (survives Mac sleep/wake)."""
    global _running
    while _running:
        remaining = deadline - time.time()
        if remaining <= 0:
            return
        time.sleep(min(_WAKE_POLL_SECONDS, remaining))


def run_scheduler(config_path: Path | None = None) -> None:
    """Interval loop that recalculates wait from wall clock after each wake."""
    global _running
    config = load_config(config_path)
    interval_minutes = resolve_scheduler_interval_minutes(config)
    bootstrap_days = config.get("collector", {}).get("bootstrap_days", 7)
    interval_seconds = max(60, int(interval_minutes) * 60)

    def shutdown(signum, frame) -> None:
        global _running
        logger.info("Shutting down...")
        _running = False

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    logger.info(
        "Bootstrap %s days full collection, then tiered mode every %s min "
        "(wake-safe poll every %ss)",
        bootstrap_days,
        interval_minutes,
        _WAKE_POLL_SECONDS,
    )
    try:
        run_collection_cycle(config_path)
    except Exception:
        logger.exception("Initial collection cycle failed; scheduler will still start")

    while _running:
        next_at = time.time() + interval_seconds
        logger.info("Next cycle in ~%s min", interval_minutes)
        _sleep_until(next_at)
        if not _running:
            break
        # If Mac slept through the deadline, run immediately after wake.
        overdue = time.time() - next_at
        if overdue > 60:
            logger.warning(
                "Wake after sleep: cycle overdue by %.0fs — running now",
                overdue,
            )
        try:
            run_collection_cycle(config_path)
        except Exception:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Alpha analytics collector scheduler")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run one collection cycle and exit",
    )
    args = parser.parse_args()

    if args.once:
        run_once(args.config)
    else:
        run_scheduler(args.config)


if __name__ == "__main__":
    main()

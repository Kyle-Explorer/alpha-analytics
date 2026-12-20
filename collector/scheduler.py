#!/usr/bin/env python3
"""Run collector scheduler cycle once or in a loop."""

from __future__ import annotations

import argparse
import signal
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.alerts import record_collector_failure, record_collector_success
from collector.fetch_snapshots import fetch_snapshots
from collector.log import get_logger
from collector.tier_manager import scheduler_interval_minutes as resolve_scheduler_interval_minutes
from db.models import get_db, is_serverless_mode, load_config
from db.timezone import now_iso

logger = get_logger("scheduler")

# Short sleeps so Mac sleep/wake cannot leave a long wall-clock wait forever.
_WAKE_POLL_SECONDS = 30
_running = True


def run_collection_cycle(config_path: Path | None = None) -> int:
    """Run one full collection cycle; record health metadata. Returns snapshot count."""
    started = now_iso()
    t0 = time.monotonic()
    logger.info("Cycle start %s", started)
    try:
        count = fetch_snapshots(config_path)
        elapsed = time.monotonic() - t0
        config = load_config(config_path)
        db = get_db(config)
        with db.connect() as conn:
            status = db.get_meta(conn, "last_collector_status") or ""
        partial_abort = status == "aborted" and is_serverless_mode(config)
        if count > 0 and not partial_abort:
            record_collector_success(config_path)
        elif count > 0 and partial_abort:
            logger.warning(
                "Cycle partial abort (serverless); not recording success captured=%s",
                count,
            )
        else:
            if status != "aborted":
                record_collector_failure(
                    RuntimeError("Cycle completed with 0 snapshots captured"),
                    config_path,
                )
            else:
                logger.warning(
                    "Cycle captured=0 with aborted status preserved (reason in meta)"
                )
        logger.info("Cycle done captured=%s elapsed=%.1fs", count, elapsed)
        return count
    except Exception as exc:
        elapsed = time.monotonic() - t0
        record_collector_failure(exc, config_path)
        logger.error("Cycle failed after %.1fs: %s", elapsed, exc)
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

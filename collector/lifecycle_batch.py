#!/usr/bin/env python3
"""Run token lifecycle reason inference once (intended for daily serverless job)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.log import get_logger
from collector.token_lifecycle_reasoner import resolve_all_lifecycle_reasons
from db.models import get_db, load_config

logger = get_logger("lifecycle_batch")


def main() -> None:
    parser = argparse.ArgumentParser(description="Resolve Alpha leave / lifecycle reasons into DB")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    config = load_config(args.config)
    db = get_db(config)
    with db.connect() as conn:
        db.backfill_listing_dates_from_snapshots(conn)
        stats = resolve_all_lifecycle_reasons(conn)
    if stats.get("total"):
        logger.info(
            "Lifecycle reasons: total=%s updated=%s manual=%s unverified=%s",
            stats["total"],
            stats["updated"],
            stats["manual"],
            stats["unverified"],
        )
    else:
        logger.info("Lifecycle reasons: nothing to process")


if __name__ == "__main__":
    main()
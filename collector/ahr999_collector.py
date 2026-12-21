from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.ahr999_coinglass import SOURCE_COINGLASS, fetch_coinglass_ahr999_history
from collector.ahr999_import import import_csv_turning_points
from collector.log import get_logger
from db.models import get_db, is_serverless_mode, load_config
from db.repositories import ahr999 as ahr999_repo
from db.timezone import now_datetime
from macro.ahr999_turning_points import detect_turning_point_candidates

logger = get_logger("ahr999_collector")

META_LAST_COLLECT = "ahr999_last_collect_date"


def ahr999_config(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("ahr999") or {}


def collect_ahr999(
    config_path: Path | None = None,
    *,
    skip_import: bool = False,
    skip_candidates: bool = False,
    skip_calibration: bool = True,
) -> dict[str, int]:
    config = load_config(config_path)
    cfg = ahr999_config(config)
    if not cfg.get("enabled", True):
        return {"enabled": 0}

    if not skip_import and not is_serverless_mode(config):
        import_csv_turning_points(config_path)

    rows = fetch_coinglass_ahr999_history(config)
    stats = {
        "source": SOURCE_COINGLASS,
        "daily_rows": len(rows),
        "candidates": 0,
        "first_date": rows[0]["date"] if rows else "",
        "last_date": rows[-1]["date"] if rows else "",
    }

    tp_cfg = cfg.get("turning_points") or {}
    db = get_db(config)
    with db.connect() as conn:
        previous = {}
        if db.uses_turso:
            previous = {r["date"]: r for r in ahr999_repo.get_daily_series(conn)}
        for row in rows:
            old = previous.get(row["date"])
            if old and all(old.get(k) == v for k, v in row.items()):
                continue
            ahr999_repo.upsert_daily(conn, row)
        db.set_meta(conn, META_LAST_COLLECT, now_datetime().date().isoformat())

        if not skip_candidates:
            daily_all = ahr999_repo.get_daily_series(conn)
            daily_df = pd.DataFrame(daily_all)
            candidates = detect_turning_point_candidates(
                daily_df,
                window_days=int(tp_cfg.get("window_days", 60)),
                low_threshold=float(tp_cfg.get("low_threshold", 0.7)),
                extreme_low_threshold=float(tp_cfg.get("extreme_low_threshold", 0.45)),
                high_threshold=float(tp_cfg.get("high_threshold", 1.2)),
            )
            confirmed = ahr999_repo.get_turning_points(conn)
            last_confirmed = max((p["date"] for p in confirmed), default=None)
            if last_confirmed:
                conn.execute(
                    """
                    DELETE FROM ahr999_turning_point_candidates
                    WHERE status = ? AND date <= ?
                    """,
                    (ahr999_repo.CANDIDATE_PENDING, last_confirmed),
                )
            for cand in candidates:
                if last_confirmed and cand["date"] <= last_confirmed:
                    continue
                if ahr999_repo.turning_point_exists(conn, cand["date"]):
                    continue
                existing = conn.execute(
                    """
                    SELECT id, status FROM ahr999_turning_point_candidates
                    WHERE date = ? AND point_type = ?
                    """,
                    (cand["date"], cand["point_type"]),
                ).fetchone()
                if existing and existing["status"] != ahr999_repo.CANDIDATE_PENDING:
                    continue
                ahr999_repo.upsert_candidate(conn, cand)
                stats["candidates"] += 1

    logger.info("AHR999 collect stats: %s", stats)
    return stats


def run_ahr999_collect_safe(config_path: Path | None = None) -> None:
    try:
        collect_ahr999(config_path)
    except Exception as exc:
        logger.error("AHR999 collect failed: %s", exc)


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect CoinGlass AHR999 daily history")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--skip-candidates", action="store_true")
    parser.add_argument("--once", action="store_true", help="兼容旧参数，直接跑一次")
    parser.add_argument("--force", action="store_true", help="兼容旧参数，直接跑一次")
    parser.add_argument("--backfill-all", action="store_true", help="兼容旧参数，CoinGlass 始终拉全量")
    parser.add_argument("--skip-calibration", action="store_true", help="兼容旧参数，已默认跳过")
    args = parser.parse_args()
    stats = collect_ahr999(args.config, skip_candidates=args.skip_candidates)
    print(stats)


if __name__ == "__main__":
    main()

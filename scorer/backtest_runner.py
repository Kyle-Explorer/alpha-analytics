from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.models import get_db, load_config
from db.timezone import now_iso, parse_ts

META_FP_BACKTEST = "futures_probability_backtest_latest"
META_FP_BACKTEST_AT = "futures_probability_backtest_last_run_at"
META_HARVEST_BACKTEST = "harvest_strategy_backtest_latest"
META_HARVEST_BACKTEST_AT = "harvest_strategy_backtest_last_run_at"

DEFAULT_MIN_INTERVAL_HOURS = 24


def _hours_since(iso_ts: str | None) -> float | None:
    if not iso_ts:
        return None
    dt = parse_ts(iso_ts)
    if not dt:
        return None
    from db.timezone import now_datetime

    return (now_datetime() - dt).total_seconds() / 3600.0


def should_run_backtest(
    conn,
    db,
    *,
    meta_at_key: str,
    min_interval_hours: int = DEFAULT_MIN_INTERVAL_HOURS,
) -> bool:
    last = db.get_meta(conn, meta_at_key)
    elapsed = _hours_since(last)
    if elapsed is None:
        return True
    return elapsed >= min_interval_hours


def run_daily_backtests(
    config_path: Path | None = None,
    *,
    force: bool = False,
    min_interval_hours: int = DEFAULT_MIN_INTERVAL_HOURS,
) -> dict[str, Any]:
    """Run FP and harvest backtests at most once per interval; store results in app_meta."""
    from scorer.futures_probability import run_backtest as run_fp_backtest
    from scorer.harvest_backtest import run_harvest_backtest

    config = load_config(config_path)
    db = get_db(config)
    out: dict[str, Any] = {"ran": [], "skipped": []}
    now = now_iso()

    with db.connect() as conn:
        run_fp = force or should_run_backtest(
            conn, db, meta_at_key=META_FP_BACKTEST_AT, min_interval_hours=min_interval_hours
        )
        run_hv = force or should_run_backtest(
            conn, db, meta_at_key=META_HARVEST_BACKTEST_AT, min_interval_hours=min_interval_hours
        )

    if run_fp:
        fp_result = run_fp_backtest(config_path, persist=True)
        out["futures_probability"] = fp_result
        out["ran"].append("futures_probability")
    else:
        with db.connect() as conn:
            out["futures_probability"] = db.get_json_meta(conn, META_FP_BACKTEST)
        out["skipped"].append("futures_probability")

    if run_hv:
        hv_result = run_harvest_backtest(config_path, persist=True)
        out["harvest_strategy"] = hv_result
        out["ran"].append("harvest_strategy")
    else:
        with db.connect() as conn:
            out["harvest_strategy"] = db.get_json_meta(conn, META_HARVEST_BACKTEST)
        out["skipped"].append("harvest_strategy")

    out["checked_at"] = now
    return out


def _read_json_meta(db, conn, key: str) -> dict[str, Any] | None:
    """Read JSON from app_meta; tolerate stale Database instances without get_json_meta."""
    if hasattr(db, "get_json_meta"):
        return db.get_json_meta(conn, key)
    raw = db.get_meta(conn, key)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def load_backtest_summary(
    db=None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Always use a fresh Database from current code; ignore cached Streamlit db instances."""
    _ = db  # kept for backward compatibility with older call sites
    cfg = config or load_config()
    fresh_db = get_db(cfg)
    with fresh_db.connect() as conn:
        return {
            "futures_probability": _read_json_meta(fresh_db, conn, META_FP_BACKTEST),
            "harvest_strategy": _read_json_meta(fresh_db, conn, META_HARVEST_BACKTEST),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run daily backtests for FP and harvest strategy")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--force", action="store_true", help="Ignore min interval and run now")
    args = parser.parse_args()
    config = load_config(args.config)
    interval = int((config.get("backtest") or {}).get("min_interval_hours") or 24)
    result = run_daily_backtests(args.config, force=args.force, min_interval_hours=interval)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

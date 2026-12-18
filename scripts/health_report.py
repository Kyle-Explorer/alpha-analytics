from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.cleanup_spot_pair_anomalies import anomaly_reason, load_spot_pair_context
from db.models import get_db, load_config
from db.timezone import cutoff_iso, now_iso
from scorer.backtest_runner import META_FP_BACKTEST, META_HARVEST_BACKTEST


TABLES = (
    "tokens",
    "snapshots",
    "harvest_scores",
    "latest_harvest_scores",
    "futures_probability_scores",
    "latest_futures_probability_scores",
    "spot_universe_candidates",
    "spot_klines",
    "events",
)


def _json_meta(conn, key: str) -> Any:
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
    if not row or not row["value"]:
        return None
    try:
        return json.loads(row["value"])
    except json.JSONDecodeError:
        return row["value"]


def _table_counts(conn) -> dict[str, int]:
    counts: dict[str, int] = {}
    existing = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    for table in TABLES:
        if table not in existing:
            counts[table] = 0
            continue
        counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    return counts


def _dbstat_sizes(conn) -> list[dict[str, Any]]:
    try:
        rows = conn.execute(
            """
            SELECT name, SUM(pgsize) AS bytes
            FROM dbstat
            GROUP BY name
            ORDER BY bytes DESC
            LIMIT 12
            """
        ).fetchall()
    except Exception:
        return []
    return [{"name": row["name"], "bytes": int(row["bytes"] or 0)} for row in rows]


def _active_zero_snapshot_tokens(conn) -> list[dict[str, Any]]:
    since = cutoff_iso(days=7)
    rows = conn.execute(
        """
        SELECT t.id, t.symbol, t.tier, t.source_type, t.spot_pair, MAX(s.captured_at) AS last_snapshot_at
        FROM tokens t
        LEFT JOIN snapshots s ON s.token_id = t.id
        WHERE COALESCE(t.offline, 0) = 0
          AND (t.is_manual = 1 OR t.tier < 10)
        GROUP BY t.id
        HAVING last_snapshot_at IS NULL OR last_snapshot_at < ?
        ORDER BY t.tier ASC, t.symbol ASC
        LIMIT 100
        """,
        (since,),
    ).fetchall()
    return [dict(row) for row in rows]


def _latest_snapshot_missing_rates(conn) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT t.id, t.symbol, s.*
        FROM tokens t
        LEFT JOIN (
            SELECT s1.* FROM snapshots s1
            JOIN (
                SELECT token_id, MAX(captured_at) AS max_captured_at
                FROM snapshots GROUP BY token_id
            ) latest ON latest.token_id = s1.token_id
                    AND latest.max_captured_at = s1.captured_at
        ) s ON s.token_id = t.id
        WHERE COALESCE(t.offline, 0) = 0
          AND (t.is_manual = 1 OR t.tier < 10)
        """
    ).fetchall()
    total = len(rows)
    fields = ("top10_pct", "holders", "market_cap", "funding_rate", "futures_open_interest")
    missing = {field: 0 for field in fields}
    futures_total = 0
    futures_missing = {"funding_rate": 0, "futures_open_interest": 0}
    for row in rows:
        for field in fields:
            if row[field] is None:
                missing[field] += 1
        if int(row["has_futures"] or 0) == 1:
            futures_total += 1
            for field in futures_missing:
                if row[field] is None:
                    futures_missing[field] += 1
    return {
        "active_tokens": total,
        "missing": missing,
        "missing_rate": {
            field: (missing[field] / total if total else 0.0) for field in fields
        },
        "futures_tokens": futures_total,
        "futures_missing_rate": {
            field: (futures_missing[field] / futures_total if futures_total else 0.0)
            for field in futures_missing
        },
    }


def _suspicious_spot_pairs(config: dict[str, Any], conn) -> list[dict[str, Any]]:
    try:
        trading_pairs, pair_assets = load_spot_pair_context(config)
    except Exception:
        trading_pairs, pair_assets = set(), {}
    rows = conn.execute(
        """
        SELECT id, symbol, spot_pair, tier
        FROM tokens
        WHERE source_type = 'spot_universe'
          AND COALESCE(is_spot_only, 0) = 1
          AND COALESCE(offline, 0) = 0
        ORDER BY symbol ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        reason = anomaly_reason(
            row["symbol"],
            row["spot_pair"],
            trading_pairs=trading_pairs if trading_pairs else None,
            pair_assets=pair_assets,
        )
        if reason:
            item = dict(row)
            item["reason"] = reason
            out.append(item)
    return out[:100]


def build_health_report(config_path: Path | None = None) -> dict[str, Any]:
    config = load_config(config_path)
    db = get_db(config)
    db_path = Path(config.get("database", {}).get("path", "data/alpha_analytics.db"))
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    with db.connect() as conn:
        return {
            "generated_at": now_iso(),
            "database": {
                "path": str(db_path),
                "size_bytes": os.path.getsize(db_path) if db_path.exists() else 0,
                "table_counts": _table_counts(conn),
                "top_table_sizes": _dbstat_sizes(conn),
            },
            "collection": {
                "active_zero_snapshot_7d": _active_zero_snapshot_tokens(conn),
                "latest_snapshot_missing": _latest_snapshot_missing_rates(conn),
            },
            "spot_quality": {
                "suspicious_spot_pairs": _suspicious_spot_pairs(config, conn),
            },
            "backtests": {
                "futures_probability": _json_meta(conn, META_FP_BACKTEST),
                "harvest_strategy": _json_meta(conn, META_HARVEST_BACKTEST),
            },
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only alpha analytics health report")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    print(json.dumps(build_health_report(args.config), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

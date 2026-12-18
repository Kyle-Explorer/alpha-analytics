from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.models import get_db, load_config
from db.timezone import now_datetime


SCORE_TABLES = {
    "harvest_scores": "harvest_score",
    "futures_probability_scores": "probability_score",
}


def _cutoffs(keep_full_days: int, keep_daily_days: int) -> tuple[str, str]:
    now = now_datetime().replace(microsecond=0)
    full_cutoff = (now - timedelta(days=keep_full_days)).isoformat()
    daily_cutoff = (now - timedelta(days=keep_daily_days)).isoformat()
    return full_cutoff, daily_cutoff


def _ids_to_keep(
    conn,
    table: str,
    score_column: str,
    *,
    full_cutoff: str,
    daily_cutoff: str,
    top_n: int,
) -> set[int]:
    keep: set[int] = set()
    for row in conn.execute(f"SELECT id FROM {table} WHERE scored_at >= ?", (full_cutoff,)):
        keep.add(int(row["id"]))

    daily_rows = conn.execute(
        f"""
        SELECT id FROM (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY token_id, substr(scored_at, 1, 10)
                       ORDER BY scored_at DESC, id DESC
                   ) AS rn
            FROM {table}
            WHERE scored_at < ? AND scored_at >= ?
        ) ranked
        WHERE rn = 1
        """,
        (full_cutoff, daily_cutoff),
    ).fetchall()
    keep.update(int(row["id"]) for row in daily_rows)

    top_rows = conn.execute(
        f"""
        SELECT id FROM (
            SELECT id,
                   ROW_NUMBER() OVER (
                       PARTITION BY substr(scored_at, 1, 10)
                       ORDER BY {score_column} DESC, scored_at DESC, id DESC
                   ) AS rn
            FROM {table}
            WHERE scored_at < ?
        ) ranked
        WHERE rn <= ?
        """,
        (daily_cutoff, top_n),
    ).fetchall()
    keep.update(int(row["id"]) for row in top_rows)
    return keep


def plan_prune(
    config_path: Path | None = None,
    *,
    keep_full_days: int = 14,
    keep_daily_days: int = 90,
    top_n: int = 50,
) -> dict[str, Any]:
    config = load_config(config_path)
    db = get_db(config)
    full_cutoff, daily_cutoff = _cutoffs(keep_full_days, keep_daily_days)
    out: dict[str, Any] = {
        "policy": {
            "keep_full_days": keep_full_days,
            "keep_daily_days": keep_daily_days,
            "top_n_after_daily_window": top_n,
            "full_cutoff": full_cutoff,
            "daily_cutoff": daily_cutoff,
        },
        "tables": {},
    }
    with db.connect() as conn:
        for table, score_column in SCORE_TABLES.items():
            total = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            keep = _ids_to_keep(
                conn,
                table,
                score_column,
                full_cutoff=full_cutoff,
                daily_cutoff=daily_cutoff,
                top_n=top_n,
            )
            out["tables"][table] = {
                "total": total,
                "keep": len(keep),
                "delete": max(total - len(keep), 0),
                "keep_ids": sorted(keep),
            }
    return out


def apply_prune(plan: dict[str, Any], config_path: Path | None = None) -> dict[str, int]:
    config = load_config(config_path)
    db = get_db(config)
    deleted: dict[str, int] = {}
    with db.connect() as conn:
        for table in SCORE_TABLES:
            keep_ids = plan["tables"][table]["keep_ids"]
            if not keep_ids:
                before = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                conn.execute(f"DELETE FROM {table}")
                deleted[table] = before
                continue
            conn.execute("DROP TABLE IF EXISTS _score_keep_ids")
            conn.execute("CREATE TEMP TABLE _score_keep_ids (id INTEGER PRIMARY KEY)")
            conn.executemany(
                "INSERT INTO _score_keep_ids (id) VALUES (?)",
                [(int(item),) for item in keep_ids],
            )
            before = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            conn.execute(f"DELETE FROM {table} WHERE id NOT IN (SELECT id FROM _score_keep_ids)")
            after = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            deleted[table] = before - after
            conn.execute("DROP TABLE IF EXISTS _score_keep_ids")
    return deleted


def _public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    compact = json.loads(json.dumps(plan))
    for stats in compact["tables"].values():
        stats.pop("keep_ids", None)
    return compact


def main() -> None:
    parser = argparse.ArgumentParser(description="Prune score history with tiered retention")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--keep-full-days", type=int, default=14)
    parser.add_argument("--keep-daily-days", type=int, default=90)
    parser.add_argument("--top-n", type=int, default=50)
    args = parser.parse_args()

    plan = plan_prune(
        args.config,
        keep_full_days=args.keep_full_days,
        keep_daily_days=args.keep_daily_days,
        top_n=args.top_n,
    )
    result: dict[str, Any] = {
        "mode": "apply" if args.apply else "dry-run",
        "plan": _public_plan(plan),
    }
    if args.apply:
        result["deleted"] = apply_prune(plan, args.config)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

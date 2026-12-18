#!/usr/bin/env python3
"""One-shot / repeatable cleanup of never-collected offline Alpha zombie rows."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.alpha_spot_graduation import (
    REVIEW_DUPLICATE_SYMBOL,
    archive_zombie_token,
    build_spot_onboard_iso_map,
    enqueue_review,
    evaluate_graduation,
    find_conflicting_live_token,
    graduate_token,
)
from collector.client import BinanceClient
from collector.token_lifecycle_reasoner import clear_weak_lifecycle_relations
from db.models import get_db, load_config
from db.timezone import now_iso


def _clear_bad_prefix_relations(conn) -> int:
    """Remove lifecycle reasons that fail stronger migration checks."""
    return clear_weak_lifecycle_relations(conn)


def cleanup_zombie_alpha(config_path: Path | None = None, *, dry_run: bool = False) -> dict:
    config = load_config(config_path)
    db = get_db(config)
    client = BinanceClient(config)
    stats = {
        "scanned": 0,
        "graduated": 0,
        "archived": 0,
        "review": 0,
        "duplicates": 0,
        "prefix_cleared": 0,
        "dry_run": dry_run,
    }
    try:
        trading_pairs = client.load_spot_trading_pairs() or set()
        onboard = build_spot_onboard_iso_map(client)
        with db.connect() as conn:
            if not dry_run:
                stats["prefix_cleared"] = _clear_bad_prefix_relations(conn)
            rows = conn.execute(
                """
                SELECT t.*,
                       (SELECT COUNT(*) FROM snapshots s WHERE s.token_id = t.id) AS snap_count
                FROM tokens t
                WHERE t.offline = 1
                  AND COALESCE(t.is_manual, 0) = 0
                  AND COALESCE(t.is_stock, 0) = 0
                  AND COALESCE(t.graduated_spot, 0) = 0
                  AND COALESCE(t.tier, 1) >= 2
                  AND NOT EXISTS (SELECT 1 FROM snapshots s WHERE s.token_id = t.id)
                ORDER BY t.symbol
                """
            ).fetchall()
            stats["scanned"] = len(rows)
            for row in rows:
                # Never auto-archive high-attention tiers 0–1 (defense in depth).
                if int(row["tier"] if row["tier"] is not None else 1) <= 1:
                    continue
                evaluation = evaluate_graduation(
                    conn,
                    row,
                    trading_pairs=trading_pairs,
                    spot_onboard_by_pair=onboard,
                )
                # Historical zombies: verified spot pair → same-row graduate (pool rules set tier).
                if evaluation.get("spot_pair") and "spot_pair_listed" in (
                    evaluation.get("reasons") or []
                ):
                    conflict = find_conflicting_live_token(
                        conn,
                        int(row["id"]),
                        spot_pair=evaluation["spot_pair"],
                        symbol=row["symbol"],
                    )
                    if conflict:
                        if dry_run:
                            stats["duplicates"] += 1
                            stats["archived"] += 1
                            continue
                        archive_zombie_token(
                            db,
                            conn,
                            int(row["id"]),
                            resolved_by="auto",
                            reason_label=(
                                f"{row['symbol']}: 僵尸同名/同现货对，已有活跃条目 "
                                f"#{conflict['id']}，已归档待确认"
                            ),
                        )
                        enqueue_review(
                            db,
                            conn,
                            row,
                            {
                                **evaluation,
                                "confidence": "medium",
                                "reasons": list(evaluation.get("reasons") or [])
                                + ["duplicate_live_row"],
                            },
                            reason_type=REVIEW_DUPLICATE_SYMBOL,
                            related_token_id=int(conflict["id"]),
                            reason_label=(
                                f"{row['symbol']}: 同名/同现货对已有活跃条目 "
                                f"#{conflict['id']}，请人工指定保留行"
                            ),
                        )
                        stats["duplicates"] += 1
                        stats["archived"] += 1
                        stats["review"] += 1
                        continue
                    if dry_run:
                        stats["graduated"] += 1
                        continue
                    graduate_token(
                        db,
                        conn,
                        int(row["id"]),
                        spot_pair=evaluation["spot_pair"],
                        spot_listed_at=evaluation.get("spot_listed_at"),
                        config=config,
                        resolved_by="auto",
                    )
                    stats["graduated"] += 1
                    continue

                # Ambiguous / no pair → archive (or review if evaluator flagged odd conflict)
                if evaluation["action"] == "review" and evaluation.get("confidence") == "low":
                    # still archive zombies with no pair — they are noise
                    pass

                if dry_run:
                    stats["archived"] += 1
                    continue
                archive_zombie_token(db, conn, int(row["id"]), resolved_by="auto")
                stats["archived"] += 1
    finally:
        client.close()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean never-collected offline Alpha zombies")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    stats = cleanup_zombie_alpha(args.config, dry_run=args.dry_run)
    print(f"[{now_iso()}] zombie cleanup: {stats}")


if __name__ == "__main__":
    main()

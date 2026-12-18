#!/usr/bin/env python3
"""One-shot: redistribute collectible tiers 2-9 by priority_score (leave 0/1 alone)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.tier_manager import (
    AUTO_TIER_MAX,
    AUTO_TIER_MIN,
    redistribute_tiers_2_to_9,
)
from db.models import get_db, load_config


COEFFICIENTS = """
分级依据 priority_score（越高 → 越靠前 → 分到更小等级 2…9）:
  Watchlist                          +1000
  阶段 harvest                       +500
    且 top10_pct ≥ top10_min_pct     +200
  阶段 accumulation                  +300
    且 top10_pct ≥ top10_min_pct     +100
  阶段 distribution                  +50
  有合约 has_futures                 +150
  harvest_score                      ×2
  top10_pct                          ×3
均分: 排序后均匀划入 2–9；不动 0/1/10。
""".strip()


def _tier_counts(conn) -> dict[int, int]:
    rows = conn.execute(
        """
        SELECT tier, COUNT(*) c FROM tokens
        WHERE offline = 0 AND is_stock = 0
        GROUP BY tier ORDER BY tier
        """
    ).fetchall()
    return {int(r["tier"]): int(r["c"]) for r in rows}


def main() -> None:
    parser = argparse.ArgumentParser(description="Redistribute tokens in tiers 2-9 evenly by priority_score")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()

    config = load_config(args.config)
    db = get_db(config)

    print(COEFFICIENTS)
    print()
    with db.connect() as conn:
        before = _tier_counts(conn)
        print("Before:", {t: before.get(t, 0) for t in range(0, 11)})
        result = redistribute_tiers_2_to_9(conn, db, config)
        after = _tier_counts(conn)
        print("After: ", {t: after.get(t, 0) for t in range(0, 11)})
        print(
            f"updated={result['updated']} total={result['total']} "
            f"per_tier={result['per_tier']} top10_min={result['top10_min_pct']}"
        )
        scores = result.get("scores") or []
        if scores:
            print("Top 5 by score:")
            for item in scores[:5]:
                print(f"  {item['symbol']}: score={item['score']:.1f} → tier {item['tier']}")
            print("Bottom 5 by score:")
            for item in scores[-5:]:
                print(f"  {item['symbol']}: score={item['score']:.1f} → tier {item['tier']}")

        # Sanity: 0/1 unchanged
        assert before.get(0, 0) == after.get(0, 0), "tier 0 count changed"
        assert before.get(1, 0) == after.get(1, 0), "tier 1 count changed"
        for t in range(AUTO_TIER_MIN, AUTO_TIER_MAX + 1):
            assert after.get(t, 0) == result["per_tier"].get(t, 0)


if __name__ == "__main__":
    main()

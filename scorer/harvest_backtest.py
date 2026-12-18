from __future__ import annotations

import argparse
import copy
import json
import random
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.models import get_db, load_config
from db.timezone import cutoff_iso, now_iso, parse_ts
from scorer.harvest_score import (
    PHASE_DISTRIBUTION,
    PHASE_HARVEST,
    _as_dict,
    compute_harvest_score,
)

META_HARVEST_BACKTEST = "harvest_strategy_backtest_latest"
META_HARVEST_BACKTEST_AT = "harvest_strategy_backtest_last_run_at"
META_HARVEST_BEST = "harvest_strategy_backtest_best"

HARVEST_HIT_EVENTS = {"harvest_active"}
DISTRIBUTION_HIT_EVENTS = {"distribution_started"}

OPTIMIZABLE_KEYS = (
    "top10_min_pct",
    "top10_weekly_drop_alert_pct",
    "holders_weekly_surge_pct",
    "price_weekly_surge_pct",
    "funding_extreme_negative_rate",
    "funding_harvest_interval_hours",
    "futures_oi_surge_pct",
    "futures_ls_account_high",
    "futures_ls_position_high",
)


def min_backtest_samples(config: dict[str, Any]) -> int:
    bt = config.get("backtest") or {}
    st = config.get("strategy") or {}
    return int(st.get("min_backtest_samples") or bt.get("min_samples") or 5)


def _sample_cutoffs(conn, *, days: int = 90, max_points: int = 12) -> list[str]:
    since = cutoff_iso(days=days)
    rows = conn.execute(
        """
        SELECT DISTINCT substr(captured_at, 1, 10) AS day
        FROM snapshots
        WHERE captured_at >= ?
        ORDER BY day ASC
        """,
        (since,),
    ).fetchall()
    days_list = [r["day"] for r in rows if r["day"]]
    if not days_list:
        return []
    if len(days_list) <= max_points:
        return [f"{d}T12:00:00+08:00" for d in days_list]
    step = max(1, len(days_list) // max_points)
    return [f"{days_list[i]}T12:00:00+08:00" for i in range(0, len(days_list), step)]


def _week_snaps_before(conn, token_id: int, cutoff: str) -> list[dict[str, Any]]:
    since_dt = parse_ts(cutoff)
    if not since_dt:
        return []
    since = (since_dt - timedelta(days=7)).replace(microsecond=0).isoformat()
    rows = conn.execute(
        """
        SELECT * FROM snapshots
        WHERE token_id = ? AND captured_at >= ? AND captured_at <= ?
        ORDER BY captured_at ASC
        """,
        (token_id, since, cutoff),
    ).fetchall()
    return [_as_dict(r) for r in rows]


def _latest_snap_at(conn, token_id: int, cutoff: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM snapshots
        WHERE token_id = ? AND captured_at <= ?
        ORDER BY captured_at DESC LIMIT 1
        """,
        (token_id, cutoff),
    ).fetchone()
    return _as_dict(row) if row else None


def _future_event_hit(
    conn,
    token_id: int,
    after: str,
    before: str,
    event_types: set[str],
) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ?
          AND event_type IN ({})
          AND event_time > ?
          AND event_time <= ?
        LIMIT 1
        """.format(",".join("?" * len(event_types))),
        (token_id, *event_types, after, before),
    ).fetchone()
    return row is not None


def _future_top10_drop(conn, token_id: int, after: str, before: str, drop_pct: float) -> bool:
    start = conn.execute(
        """
        SELECT top10_pct FROM snapshots
        WHERE token_id = ? AND captured_at <= ?
        ORDER BY captured_at DESC LIMIT 1
        """,
        (token_id, after),
    ).fetchone()
    end = conn.execute(
        """
        SELECT top10_pct FROM snapshots
        WHERE token_id = ? AND captured_at <= ?
        ORDER BY captured_at DESC LIMIT 1
        """,
        (token_id, before),
    ).fetchone()
    if not start or not end or start["top10_pct"] is None or end["top10_pct"] is None:
        return False
    return float(end["top10_pct"]) - float(start["top10_pct"]) <= -drop_pct


def _score_all_at(conn, cutoff: str, strategy: dict[str, Any]) -> list[dict[str, Any]]:
    tokens = conn.execute(
        """
        SELECT id FROM tokens
        WHERE is_stock = 0 AND (offline = 0 OR is_manual = 1)
        """
    ).fetchall()
    scored: list[dict[str, Any]] = []
    for t in tokens:
        latest = _latest_snap_at(conn, t["id"], cutoff)
        if not latest:
            continue
        week = _week_snaps_before(conn, t["id"], cutoff)
        result = compute_harvest_score(latest, week, strategy)
        scored.append(
            {
                "token_id": t["id"],
                "harvest_score": result["harvest_score"],
                "phase": result["phase"],
            }
        )
    return scored


def _board_at(scored: list[dict[str, Any]], board: str, strategy: dict[str, Any]) -> list[int]:
    top10_min = strategy.get("top10_min_pct", 95.0)
    if board == "harvest":
        items = [
            s
            for s in scored
            if s["phase"] == PHASE_HARVEST and s.get("harvest_score") is not None
        ]
        items.sort(key=lambda x: (-x["harvest_score"], x["token_id"]))
        return [s["token_id"] for s in items[:50]]
    if board == "distribution":
        items = [s for s in scored if s["phase"] == PHASE_DISTRIBUTION]
        items.sort(key=lambda x: (-x.get("harvest_score", 0), x["token_id"]))
        return [s["token_id"] for s in items[:50]]
    return []


def _future_oi_surge(
    conn,
    token_id: int,
    after: str,
    before: str,
    surge_pct: float,
) -> bool:
    rows = conn.execute(
        """
        SELECT futures_open_interest FROM snapshots
        WHERE token_id = ? AND captured_at > ? AND captured_at <= ?
          AND futures_open_interest IS NOT NULL
        ORDER BY captured_at ASC
        """,
        (token_id, after, before),
    ).fetchall()
    if len(rows) < 2:
        return False
    start_oi = float(rows[0]["futures_open_interest"])
    if start_oi <= 0:
        return False
    max_oi = max(float(r["futures_open_interest"]) for r in rows)
    change = (max_oi - start_oi) / start_oi * 100.0
    return change >= surge_pct


def _future_ls_crowded(
    conn,
    token_id: int,
    after: str,
    before: str,
    *,
    account_high: float,
    position_high: float,
) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM snapshots
        WHERE token_id = ? AND captured_at > ? AND captured_at <= ?
          AND (
              (futures_ls_account_ratio IS NOT NULL AND futures_ls_account_ratio >= ?)
              OR (futures_ls_position_ratio IS NOT NULL AND futures_ls_position_ratio >= ?)
          )
        LIMIT 1
        """,
        (token_id, after, before, account_high, position_high),
    ).fetchone()
    return row is not None


def _positive_labels(conn, token_id: int, cutoff: str, board: str, strategy: dict[str, Any]) -> bool:
    cutoff_dt = parse_ts(cutoff)
    if not cutoff_dt:
        return False
    horizon = (cutoff_dt + timedelta(days=7)).replace(microsecond=0).isoformat()
    if board == "harvest":
        if _future_event_hit(conn, token_id, cutoff, horizon, HARVEST_HIT_EVENTS):
            return True
        snap = _latest_snap_at(conn, token_id, cutoff)
        if not snap or snap.get("has_futures") != 1:
            return False
        extreme = strategy.get("funding_extreme_negative_rate", -0.0088)
        future = conn.execute(
            """
            SELECT funding_rate FROM snapshots
            WHERE token_id = ? AND captured_at > ? AND captured_at <= ?
              AND funding_rate IS NOT NULL
            ORDER BY captured_at ASC
            """,
            (token_id, cutoff, horizon),
        ).fetchall()
        if any(r["funding_rate"] is not None and r["funding_rate"] <= extreme for r in future):
            return True
        oi_surge = strategy.get("futures_oi_surge_pct", 30.0)
        if _future_oi_surge(conn, token_id, cutoff, horizon, oi_surge):
            return True
        return _future_ls_crowded(
            conn,
            token_id,
            cutoff,
            horizon,
            account_high=strategy.get("futures_ls_account_high", 2.0),
            position_high=strategy.get("futures_ls_position_high", 2.0),
        )
    if board == "distribution":
        if _future_event_hit(conn, token_id, cutoff, horizon, DISTRIBUTION_HIT_EVENTS):
            return True
        return _future_top10_drop(
            conn,
            token_id,
            cutoff,
            horizon,
            strategy.get("top10_weekly_drop_alert_pct", 5.0),
        )
    return False


def _evaluate_board(
    conn,
    cutoff: str,
    board: str,
    strategy: dict[str, Any],
) -> dict[str, Any]:
    scored = _score_all_at(conn, cutoff, strategy)
    board_ids = _board_at(scored, board, strategy)
    positives = [tid for tid in board_ids if _positive_labels(conn, tid, cutoff, board, strategy)]
    top10 = board_ids[:10]
    top20 = board_ids[:20]
    t10_hits = sum(1 for tid in top10 if tid in positives)
    t20_hits = sum(1 for tid in top20 if tid in positives)
    false_pos = max(0, len(top20) - t20_hits)
    return {
        "board_size": len(board_ids),
        "top10_hits": t10_hits,
        "top20_hits": t20_hits,
        "top10_total": len(top10),
        "top20_total": len(top20),
        "false_positives_top20": false_pos,
        "positive_total": len(positives),
    }


def run_harvest_backtest(
    config_path: Path | None = None,
    *,
    persist: bool = False,
    strategy_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config = load_config(config_path)
    db = get_db(config)
    strategy = copy.deepcopy(config.get("strategy") or {})
    if strategy_override:
        strategy.update(strategy_override)
    min_samples = min_backtest_samples(config)

    board_stats: dict[str, list[dict[str, Any]]] = {"harvest": [], "distribution": []}

    with db.connect() as conn:
        cutoffs = _sample_cutoffs(conn)
        for cutoff in cutoffs:
            for board in ("harvest", "distribution"):
                board_stats[board].append(_evaluate_board(conn, cutoff, board, strategy))

    def _aggregate(board: str) -> dict[str, Any]:
        rows = board_stats[board]
        if not rows:
            return {"samples": 0, "top10_hit_rate": None, "top20_hit_rate": None, "false_positive_rate": None}
        t10 = sum(r["top10_hits"] for r in rows)
        t20 = sum(r["top20_hits"] for r in rows)
        t10n = sum(r["top10_total"] for r in rows)
        t20n = sum(r["top20_total"] for r in rows)
        fp = sum(r["false_positives_top20"] for r in rows)
        return {
            "samples": len(rows),
            "top10_hit_rate": round(t10 / t10n, 4) if t10n else None,
            "top20_hit_rate": round(t20 / t20n, 4) if t20n else None,
            "false_positive_rate": round(fp / t20n, 4) if t20n else None,
            "top10_hits": t10,
            "top20_hits": t20,
        }

    harvest_agg = _aggregate("harvest")
    dist_agg = _aggregate("distribution")
    total_samples = harvest_agg["samples"] + dist_agg["samples"]
    insufficient = total_samples < min_samples

    result: dict[str, Any] = {
        "min_samples": min_samples,
        "insufficient_samples": insufficient,
        "cutoff_points": len(cutoffs),
        "strategy": {k: strategy.get(k) for k in OPTIMIZABLE_KEYS if k in strategy},
        "harvest_board": harvest_agg,
        "distribution_board": dist_agg,
        "run_at": now_iso(),
    }

    if persist:
        with db.connect() as conn:
            db.set_json_meta(conn, META_HARVEST_BACKTEST, result)
            db.set_meta(conn, META_HARVEST_BACKTEST_AT, now_iso())
    return result


def _board_metric(board: dict[str, Any], *, fp_weight: float = 0.5) -> float:
    hit = float(board.get("top20_hit_rate") or 0)
    fp = float(board.get("false_positive_rate") or 0)
    return hit - fp_weight * fp


def _optimize_metric(
    res: dict[str, Any],
    *,
    baseline_dist_top20: float,
) -> float:
    hb = res.get("harvest_board") or {}
    db = res.get("distribution_board") or {}
    harvest_score = _board_metric(hb, fp_weight=0.5)
    dist_score = _board_metric(db, fp_weight=0.3)
    dist_top20 = float(db.get("top20_hit_rate") or 0)
    regression_penalty = max(0.0, baseline_dist_top20 - dist_top20 - 0.03) * 2.0
    return 0.55 * harvest_score + 0.45 * dist_score - regression_penalty


def optimize_harvest_strategy(
    config_path: Path | None = None,
    *,
    iterations: int = 30,
) -> dict[str, Any]:
    config = load_config(config_path)
    db = get_db(config)
    base = copy.deepcopy(config.get("strategy") or {})
    best = copy.deepcopy(base)
    best_result = run_harvest_backtest(config_path, strategy_override=best)
    min_samples = min_backtest_samples(config)

    if best_result.get("insufficient_samples"):
        return {
            "error": "insufficient_samples",
            "min_samples": min_samples,
            "backtest": best_result,
            "strategy": best,
        }

    baseline_dist_top20 = float(
        (best_result.get("distribution_board") or {}).get("top20_hit_rate") or 0
    )
    best_metric = _optimize_metric(best_result, baseline_dist_top20=baseline_dist_top20)

    ranges = {
        "top10_min_pct": (90.0, 98.0),
        "top10_weekly_drop_alert_pct": (3.0, 8.0),
        "holders_weekly_surge_pct": (10.0, 35.0),
        "price_weekly_surge_pct": (50.0, 200.0),
        "funding_extreme_negative_rate": (-0.02, -0.005),
        "funding_harvest_interval_hours": (1, 8),
        "futures_oi_surge_pct": (15.0, 80.0),
        "futures_ls_account_high": (1.5, 4.0),
        "futures_ls_position_high": (1.5, 4.0),
    }

    for _ in range(iterations):
        trial = copy.deepcopy(base)
        key = random.choice(list(ranges.keys()))
        low, high = ranges[key]
        if key == "funding_harvest_interval_hours":
            trial[key] = random.choice([1, 2, 4, 8])
        elif isinstance(low, int):
            trial[key] = random.randint(int(low), int(high))
        else:
            trial[key] = round(random.uniform(low, high), 4)

        result = run_harvest_backtest(config_path, strategy_override=trial)
        m = _optimize_metric(result, baseline_dist_top20=baseline_dist_top20)
        if m >= best_metric:
            best_metric = m
            best = trial
            best_result = result

    payload = {
        "strategy": {k: best.get(k) for k in OPTIMIZABLE_KEYS},
        "backtest": best_result,
        "metric": round(best_metric, 4),
        "run_at": now_iso(),
        "note": "Suggested params only; config.yaml not modified automatically.",
    }
    with db.connect() as conn:
        db.set_json_meta(conn, META_HARVEST_BEST, payload)
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Harvest strategy backtest")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--backtest", action="store_true")
    parser.add_argument("--optimize", action="store_true")
    parser.add_argument("--iterations", type=int, default=30)
    args = parser.parse_args()

    if args.optimize:
        result = optimize_harvest_strategy(args.config, iterations=args.iterations)
    else:
        result = run_harvest_backtest(args.config, persist=True)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

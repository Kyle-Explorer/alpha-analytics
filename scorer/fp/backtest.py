from __future__ import annotations

import json
import random
import statistics
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from db.models import get_db, load_config
from db.timezone import now_iso, parse_ts

from scorer.fp.config import (
    default_weights,
    hot_day_threshold,
    min_backtest_samples,
    min_weight_optimize_samples,
)
from scorer.fp.constants import META_FP_BACKTEST, META_FP_BACKTEST_AT, META_WEIGHTS_KEY
from scorer.fp.features import (
    build_daily_volume_map,
    compute_token_features,
    load_hot_sectors,
    median_volume,
    snapshot_value,
)
from scorer.fp.scoring import (
    get_no_futures_candidates,
    load_weights,
    score_from_features,
)

def _listing_labels(conn) -> list[dict[str, Any]]:
    """Ground truth: first snapshot where has_futures=1, merged with futures_listed events."""
    rows = conn.execute(
        """
        SELECT s.token_id, t.symbol, MIN(s.captured_at) AS listed_at
        FROM snapshots s
        JOIN tokens t ON t.id = s.token_id
        WHERE s.has_futures = 1
          AND t.is_stock = 0
        GROUP BY s.token_id
        ORDER BY listed_at ASC
        """
    ).fetchall()
    by_token: dict[int, dict[str, Any]] = {}
    for row in rows:
        prior = conn.execute(
            """
            SELECT 1 FROM snapshots
            WHERE token_id = ? AND captured_at < ? AND has_futures = 1
            LIMIT 1
            """,
            (row["token_id"], row["listed_at"]),
        ).fetchone()
        if prior:
            continue
        by_token[int(row["token_id"])] = dict(row)

    event_rows = conn.execute(
        """
        SELECT e.token_id, t.symbol, MIN(e.event_time) AS listed_at
        FROM events e
        JOIN tokens t ON t.id = e.token_id
        WHERE e.event_type = 'futures_listed'
          AND t.is_stock = 0
        GROUP BY e.token_id
        """
    ).fetchall()
    for row in event_rows:
        token_id = int(row["token_id"])
        listed_at = row["listed_at"]
        existing = by_token.get(token_id)
        if existing is None or listed_at < existing["listed_at"]:
            by_token[token_id] = {
                "token_id": token_id,
                "symbol": row["symbol"],
                "listed_at": listed_at,
                "source": "event",
            }
        elif existing.get("source") != "event":
            existing["source"] = "snapshot"

    labels = list(by_token.values())
    labels.sort(key=lambda x: x["listed_at"])
    return labels


def _ranking_metrics(ranks: list[int]) -> dict[str, Any]:
    """Ranking quality for single-relevant-item queries."""
    if not ranks:
        return {
            "mrr": None,
            "precision_at_10": None,
            "precision_at_20": None,
            "precision_at_50": None,
            "ndcg_at_10": None,
            "ndcg_at_20": None,
            "ndcg_at_50": None,
        }

    def precision_at(k: int) -> float:
        return round(sum(1 for r in ranks if r <= k) / (len(ranks) * k), 4)

    def ndcg_at(k: int) -> float:
        import math

        scores = []
        for rank in ranks:
            if rank <= k:
                dcg = 1.0 / math.log2(rank + 1)
                idcg = 1.0 / math.log2(2)
                scores.append(dcg / idcg)
            else:
                scores.append(0.0)
        return round(sum(scores) / len(scores), 4)

    mrr = round(sum(1.0 / r for r in ranks) / len(ranks), 4)
    return {
        "mrr": mrr,
        "precision_at_10": precision_at(10),
        "precision_at_20": precision_at(20),
        "precision_at_50": precision_at(50),
        "ndcg_at_10": ndcg_at(10),
        "ndcg_at_20": ndcg_at(20),
        "ndcg_at_50": ndcg_at(50),
    }


def _score_candidates_at(
    conn,
    *,
    cutoff: str,
    event_time: datetime,
    config: dict[str, Any],
    weights: dict[str, dict[str, float]],
    hot_threshold: float,
) -> list[tuple[int, float]]:
    candidates = conn.execute(
        """
        SELECT t.*, s.captured_at, s.volume_24h, s.holders, s.price, s.has_futures
        FROM tokens t
        JOIN snapshots s ON s.token_id = t.id
        JOIN (
            SELECT token_id, MAX(captured_at) AS max_captured_at
            FROM snapshots
            WHERE captured_at <= ?
            GROUP BY token_id
        ) latest ON latest.token_id = s.token_id AND latest.max_captured_at = s.captured_at
        WHERE t.is_stock = 0 AND (t.offline = 0 OR t.is_manual = 1)
          AND s.has_futures = 0
        """,
        (cutoff,),
    ).fetchall()
    if len(candidates) < 5:
        return []

    since = (event_time - timedelta(days=14)).replace(microsecond=0).isoformat()
    histories: dict[int, list] = {}
    for c in candidates:
        histories[c["id"]] = conn.execute(
            """
            SELECT * FROM snapshots
            WHERE token_id = ? AND captured_at >= ? AND captured_at <= ?
            ORDER BY captured_at ASC
            """,
            (c["id"], since, cutoff),
        ).fetchall()

    daily_volumes = build_daily_volume_map(histories)
    cross_vol, cross_vol7, cross_holders = [], [], []
    for c in candidates:
        hist = histories.get(c["id"]) or []
        if not hist:
            continue
        week = hist[-7:] if len(hist) >= 7 else hist
        v = snapshot_value(hist[-1], "volume_24h")
        m7 = median_volume(week)
        h = snapshot_value(hist[-1], "holders")
        if v is not None:
            cross_vol.append(v)
        if m7 is not None:
            cross_vol7.append(m7)
        if h is not None:
            cross_holders.append(h)

    hot_sectors = load_hot_sectors(config)
    scored_list: list[tuple[int, float]] = []
    for c in candidates:
        hist = histories.get(c["id"]) or []
        if not hist:
            continue
        feat = compute_token_features(
            c,
            hist,
            daily_volumes=daily_volumes,
            hot_threshold=hot_threshold,
            hot_sectors=hot_sectors,
            conn=conn,
            cross_volume_24h=cross_vol,
            cross_volume_7d_median=cross_vol7,
            cross_holders=cross_holders,
            config=config,
        )
        score, _, _ = score_from_features(feat["normalized"], weights, config)
        scored_list.append((c["id"], score))
    scored_list.sort(key=lambda x: (-x[1], x[0]))
    return scored_list


def run_backtest(
    config_path: Path | None = None,
    *,
    persist: bool = False,
    weights_override: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    config = load_config(config_path)
    db = get_db(config)
    weights = weights_override or load_weights(db, config)
    hot_threshold = hot_day_threshold(config)
    min_samples = min_backtest_samples(config)

    cutoff_offsets_days = (1, 3, 7)
    top_hits = {10: 0, 20: 0, 50: 0}
    bucket_defs = {"ge80": 0, "65_79": 0, "45_64": 0, "lt45": 0}
    bucket_hits = {k: 0 for k in bucket_defs}
    lead_days: list[float] = []
    ranks: list[int] = []
    sample_cutoffs: dict[str, int] = {f"T-{days}d": 0 for days in cutoff_offsets_days}
    label_sample_counts: dict[int, int] = {}
    samples = 0

    with db.connect() as conn:
        labels = _listing_labels(conn)

    if not labels:
        result = {
            "samples": 0,
            "min_samples": min_samples,
            "insufficient_samples": True,
            "error": "no valid futures listing labels",
            "run_at": now_iso(),
        }
        if persist:
            with db.connect() as conn:
                db.set_json_meta(conn, META_FP_BACKTEST, result)
                db.set_meta(conn, META_FP_BACKTEST_AT, now_iso())
        return result

    for label in labels:
        listed_at = parse_ts(label["listed_at"])
        if not listed_at:
            continue
        event_time = listed_at
        for offset_days in cutoff_offsets_days:
            cutoff = (event_time - timedelta(days=offset_days)).replace(microsecond=0).isoformat()

            with db.connect() as conn:
                row = conn.execute(
                    """
                    SELECT has_futures FROM snapshots
                    WHERE token_id = ? AND captured_at <= ?
                    ORDER BY captured_at DESC LIMIT 1
                    """,
                    (label["token_id"], cutoff),
                ).fetchone()
                if not row or row["has_futures"] == 1:
                    continue

                scored_list = _score_candidates_at(
                    conn,
                    cutoff=cutoff,
                    event_time=event_time,
                    config=config,
                    weights=weights,
                    hot_threshold=hot_threshold,
                )
                if not scored_list:
                    continue

                rank = next(
                    (i + 1 for i, (tid, _) in enumerate(scored_list) if tid == label["token_id"]),
                    None,
                )
                if rank is None:
                    continue

                for tid, score in scored_list:
                    if score >= 80:
                        bucket = "ge80"
                    elif score >= 65:
                        bucket = "65_79"
                    elif score >= 45:
                        bucket = "45_64"
                    else:
                        bucket = "lt45"
                    bucket_defs[bucket] += 1
                    if tid == label["token_id"]:
                        bucket_hits[bucket] += 1

                samples += 1
                label_sample_counts[int(label["token_id"])] = label_sample_counts.get(int(label["token_id"]), 0) + 1
                sample_cutoffs[f"T-{offset_days}d"] += 1
                ranks.append(rank)
                for k in top_hits:
                    if rank <= k:
                        top_hits[k] += 1

                cutoff_dt = parse_ts(cutoff)
                lead_days.append(
                    max(0.0, (event_time - cutoff_dt).total_seconds() / 86400)
                    if cutoff_dt
                    else 0.0
                )

    insufficient = samples < min_samples
    bucket_hit_rates = {
        k: round(bucket_hits[k] / bucket_defs[k], 4) if bucket_defs[k] else None
        for k in bucket_defs
    }

    result: dict[str, Any] = {
        "samples": samples,
        "unique_label_samples": len(label_sample_counts),
        "min_samples": min_samples,
        "insufficient_samples": insufficient,
        "top10_hit_rate": round(top_hits[10] / samples, 4) if samples else None,
        "top20_hit_rate": round(top_hits[20] / samples, 4) if samples else None,
        "top50_hit_rate": round(top_hits[50] / samples, 4) if samples else None,
        "avg_lead_days": round(statistics.mean(lead_days), 2) if lead_days else None,
        "top_hits": top_hits,
        "bucket_counts": bucket_defs,
        "bucket_hit_rates": bucket_hit_rates,
        "calibration_buckets": {
            k: {"count": bucket_defs[k], "hits": bucket_hits[k], "hit_rate": bucket_hit_rates[k]}
            for k in bucket_defs
        },
        "high_score_hit_rate": bucket_hit_rates.get("ge80"),
        "ranking_metrics": _ranking_metrics(ranks),
        "sample_cutoffs": sample_cutoffs,
        "label_sources": {
            "snapshot": sum(1 for lb in labels if lb.get("source") != "event"),
            "event": sum(1 for lb in labels if lb.get("source") == "event"),
            "total_labels": len(labels),
        },
        "run_at": now_iso(),
    }
    if persist:
        with db.connect() as conn:
            db.set_json_meta(conn, META_FP_BACKTEST, result)
            db.set_meta(conn, META_FP_BACKTEST_AT, now_iso())
    return result


def optimize_weights(config_path: Path | None = None, *, iterations: int = 40) -> dict[str, Any]:
    config = load_config(config_path)
    db = get_db(config)
    base = default_weights(config)
    production = load_weights(db, config)
    best_result = run_backtest(config_path, weights_override=production)
    min_samples = min_backtest_samples(config)
    min_opt_samples = min_weight_optimize_samples(config)

    if best_result.get("insufficient_samples") or best_result.get("samples", 0) < min_opt_samples:
        return {
            "error": "insufficient_samples",
            "min_samples": min_samples,
            "min_weight_optimize_samples": min_opt_samples,
            "note": "FP 权重优化需更多 label，当前仅积累样本，不自动写入生产权重",
            "backtest": best_result,
            "weights": production,
        }

    best = json.loads(json.dumps(production))
    best_metric = best_result.get("top20_hit_rate") or 0

    for _ in range(iterations):
        trial = json.loads(json.dumps(base))
        for tier in ("S", "A", "B"):
            for key in trial[tier]:
                if trial[tier][key] <= 0:
                    continue
                factor = random.uniform(0.7, 1.3)
                trial[tier][key] = max(0.0, round(trial[tier][key] * factor, 2))

        result = run_backtest(config_path, weights_override=trial)
        metric = result.get("top20_hit_rate") or 0
        if metric >= best_metric:
            best_metric = metric
            best = trial
            best_result = result

    with db.connect() as conn:
        db.set_meta(conn, META_WEIGHTS_KEY, json.dumps(best, ensure_ascii=False))
    return {"weights": best, "backtest": best_result, "top20_hit_rate": best_metric}

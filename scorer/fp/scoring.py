from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from db.models import get_db, load_config
from db.timezone import now_iso

from scorer.fp.config import default_weights, hot_day_threshold, level_thresholds, score_penalties
from scorer.fp.constants import A_FEATURES, B_FEATURES, META_WEIGHTS_KEY, S_FEATURES
from scorer.fp.features import (
    build_daily_volume_map,
    build_stored_features,
    compute_token_features,
    load_hot_sectors,
    median_volume,
    snapshot_value,
)

def probability_level(score: float, thresholds: dict[str, float]) -> str:
    if score >= thresholds["very_high"]:
        return "very_high"
    if score >= thresholds["high"]:
        return "high"
    if score >= thresholds["medium"]:
        return "medium"
    return "low"


def score_from_features(
    features: dict[str, float | None],
    weights: dict[str, dict[str, float]],
    config: dict[str, Any] | None = None,
) -> tuple[float, dict[str, Any], dict[str, list[str]]]:
    explain: dict[str, list[str]] = {"S": [], "A": [], "B": [], "Penalty": []}
    details: dict[str, Any] = {"missing": [], "used_weights": {}}
    total_weight = 0.0
    weighted_sum = 0.0

    for tier, feat_names in (("S", S_FEATURES), ("A", A_FEATURES), ("B", B_FEATURES)):
        tier_weights = weights.get(tier) or {}
        for name in feat_names:
            w = float(tier_weights.get(name, 0))
            if w <= 0:
                continue
            val = features.get(name)
            if val is None:
                details["missing"].append(name)
                continue
            val = max(0.0, min(1.0, float(val)))
            contrib = w * val
            weighted_sum += contrib
            total_weight += w
            details["used_weights"][name] = w
            explain[tier].append(f"+{contrib:.1f} {name}")

    if total_weight <= 0:
        return 0.0, details, explain

    score = weighted_sum / total_weight * 100.0
    score = max(0.0, min(100.0, round(score, 2)))

    raw = features
    penalties = score_penalties(config)
    weak = penalties["weak_price_momentum"]
    if raw.get("price_momentum_score") is not None and raw["price_momentum_score"] < weak["feature_threshold"]:
        explain["Penalty"].append(f"-{int(weak['points'])} weak_price_momentum")
        score = max(0.0, score - weak["points"])
    extreme = penalties["extreme_volatility"]
    if raw.get("volatility_score") is not None and raw["volatility_score"] < extreme["feature_threshold"]:
        explain["Penalty"].append(f"-{int(extreme['points'])} extreme_volatility")
        score = max(0.0, score - extreme["points"])

    return score, details, explain


def load_weights(db, config: dict[str, Any]) -> dict[str, dict[str, float]]:
    defaults = default_weights(config)
    with db.connect() as conn:
        raw = db.get_meta(conn, META_WEIGHTS_KEY)
    if not raw:
        return defaults
    try:
        saved = json.loads(raw)
        merged = {}
        for tier in ("S", "A", "B"):
            merged[tier] = {**defaults.get(tier, {}), **(saved.get(tier) or {})}
        return merged
    except json.JSONDecodeError:
        return defaults


def save_weights(db, weights: dict[str, dict[str, float]]) -> None:
    with db.connect() as conn:
        db.set_meta(conn, META_WEIGHTS_KEY, json.dumps(weights, ensure_ascii=False))


def get_no_futures_candidates(conn) -> list:
    return conn.execute(
        """
        SELECT t.*, s.captured_at, s.volume_24h, s.holders, s.price, s.has_futures
        FROM tokens t
        JOIN snapshots s ON s.token_id = t.id
        JOIN (
            SELECT token_id, MAX(captured_at) AS max_captured_at
            FROM snapshots GROUP BY token_id
        ) latest ON latest.token_id = s.token_id AND latest.max_captured_at = s.captured_at
        WHERE t.is_stock = 0 AND (t.offline = 0 OR t.is_manual = 1)
          AND s.has_futures = 0
        ORDER BY t.symbol
        """
    ).fetchall()


def score_futures_probability(config_path: Path | None = None) -> int:
    config = load_config(config_path)
    db = get_db(config)
    weights = load_weights(db, config)
    thresholds = level_thresholds(config)
    hot_threshold = hot_day_threshold(config)
    hot_sectors = load_hot_sectors(config)
    scored_at = now_iso()
    since_days = 14

    with db.connect() as conn:
        candidates = get_no_futures_candidates(conn)
        if not candidates:
            print("No no-futures candidates.")
            return 0

        histories: dict[int, list] = {}
        for row in candidates:
            histories[row["id"]] = db.get_snapshot_history(conn, row["id"], since_days=since_days)

        daily_volumes = build_daily_volume_map(histories)

        cross_vol = []
        cross_vol7 = []
        cross_holders = []
        pre_features: dict[int, dict] = {}

        for row in candidates:
            hist = histories[row["id"]]
            if not hist:
                continue
            week = hist[-7:] if len(hist) >= 7 else hist
            vol = snapshot_value(hist[-1], "volume_24h")
            med7 = median_volume(week)
            hol = snapshot_value(hist[-1], "holders")
            if vol is not None:
                cross_vol.append(vol)
            if med7 is not None:
                cross_vol7.append(med7)
            if hol is not None:
                cross_holders.append(hol)

        for row in candidates:
            hist = histories.get(row["id"]) or []
            if not hist:
                continue
            feat = compute_token_features(
                row,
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
            pre_features[row["id"]] = feat

        count = 0
        for row in candidates:
            feat = pre_features.get(row["id"])
            if not feat:
                continue
            score, details, explain = score_from_features(feat["normalized"], weights, config)
            level = probability_level(score, thresholds)
            db.upsert_futures_probability_score(
                conn,
                {
                    "token_id": row["id"],
                    "scored_at": scored_at,
                    "probability_score": score,
                    "probability_level": level,
                    "features": build_stored_features(feat),
                    "weights": weights,
                    "details": details,
                    "score_explain": explain,
                },
            )
            count += 1

    print(f"Scored {count} no-futures tokens for Futures Probability.")
    return count

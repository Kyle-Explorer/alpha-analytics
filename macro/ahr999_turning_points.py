from __future__ import annotations

from typing import Any

import pandas as pd

from db.repositories.ahr999 import POINT_TYPE_HIGH, POINT_TYPE_LOW

CANDIDATE_STATUS_PENDING = "pending"


def detect_turning_point_candidates(
    daily_df: pd.DataFrame,
    *,
    window_days: int = 60,
    low_threshold: float = 0.7,
    extreme_low_threshold: float = 0.45,
    high_threshold: float = 1.2,
) -> list[dict[str, Any]]:
    if daily_df.empty:
        return []
    df = daily_df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)
    if len(df) < window_days * 2 + 1:
        return []

    half = window_days // 2
    candidates: list[dict[str, Any]] = []
    values = df["ahr999"].astype(float)
    recent = values.tail(365)

    for i in range(half, len(df) - half):
        window = values.iloc[i - half : i + half + 1]
        current = float(values.iloc[i])
        row = df.iloc[i]
        date_str = row["date"].strftime("%Y-%m-%d")
        btc_price = float(row["btc_close"]) if pd.notna(row.get("btc_close")) else None

        if current == window.min() and current <= low_threshold:
            is_extreme = current <= extreme_low_threshold
            score = max(0.0, (low_threshold - current) / max(low_threshold, 0.01))
            if is_extreme:
                score += 1.0
            candidates.append(
                {
                    "date": date_str,
                    "point_type": POINT_TYPE_LOW,
                    "ahr999": current,
                    "btc_price": btc_price,
                    "score": round(score, 4),
                    "reason": {
                        "kind": "local_min",
                        "window_days": window_days,
                        "threshold": low_threshold,
                        "extreme": is_extreme,
                        "extreme_threshold": extreme_low_threshold,
                    },
                }
            )
        elif current == window.max() and current >= high_threshold:
            p90 = float(recent.quantile(0.9)) if len(recent) >= 10 else high_threshold
            is_extreme = current >= p90
            score = max(0.0, (current - high_threshold) / max(high_threshold, 0.01))
            if is_extreme:
                score += 1.0
            candidates.append(
                {
                    "date": date_str,
                    "point_type": POINT_TYPE_HIGH,
                    "ahr999": current,
                    "btc_price": btc_price,
                    "score": round(score, 4),
                    "reason": {
                        "kind": "local_max",
                        "window_days": window_days,
                        "threshold": high_threshold,
                        "extreme": is_extreme,
                        "recent_p90": p90,
                    },
                }
            )

    return _dedupe_candidates(candidates)


def _dedupe_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for item in candidates:
        key = (item["date"], item["point_type"])
        prev = by_key.get(key)
        if prev is None or item.get("score", 0) > prev.get("score", 0):
            by_key[key] = item
    return sorted(by_key.values(), key=lambda x: x["date"])

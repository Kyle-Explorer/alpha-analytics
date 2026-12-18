from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime
from typing import Any

from db.timezone import APP_TZ, cutoff_iso, parse_ts
from db.util_math import pct_change

from scorer.fp.constants import BINANCE_ACTION_EVENTS
from scorer.fp.config import bell_curves, fp_config


def _curve(curves: dict[str, dict[str, float]], name: str) -> dict[str, float]:
    return curves.get(name) or bell_curves(None)[name]

def rank_pct(values: list[float], value: float | None) -> float | None:
    if value is None or not values:
        return None
    valid = sorted(v for v in values if v is not None)
    if not valid:
        return None
    below = sum(1 for v in valid if v < value)
    return round(below / len(valid) * 100, 2)


def bell_score(
    x: float,
    *,
    low: float,
    peak_start: float,
    peak_end: float,
    high: float,
) -> float:
    """0-1 bell-shaped score; peak between peak_start and peak_end."""
    if x <= low or x >= high:
        return 0.0
    if peak_start <= x <= peak_end:
        return 1.0
    if x < peak_start:
        return (x - low) / (peak_start - low)
    return (high - x) / (high - peak_end)


def snapshot_value(row, key: str) -> float | None:
    if row is None:
        return None
    val = row[key] if key in row.keys() else None
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def snapshots_by_day(snaps: list) -> dict[str, Any]:
    """Keep last snapshot per calendar day."""
    by_day: dict[str, Any] = {}
    for s in snaps:
        ts = parse_ts(s["captured_at"])
        if not ts:
            continue
        day = ts.date().isoformat()
        by_day[day] = s
    return by_day


def median_volume(snaps: list) -> float | None:
    vols = [snapshot_value(s, "volume_24h") for s in snaps]
    vols = [v for v in vols if v is not None and v > 0]
    if not vols:
        return None
    return float(statistics.median(vols))


def price_volatility_pct(snaps: list) -> float | None:
    prices = [snapshot_value(s, "price") for s in snaps if snapshot_value(s, "price")]
    if len(prices) < 2:
        return None
    returns = []
    for i in range(1, len(prices)):
        if prices[i - 1] and prices[i - 1] > 0:
            returns.append((prices[i] - prices[i - 1]) / prices[i - 1] * 100)
    if len(returns) < 2:
        return None
    return float(statistics.pstdev(returns))


def volume_cv_score(
    snaps: list,
    curves: dict[str, dict[str, float]] | None = None,
) -> float | None:
    vols = [snapshot_value(s, "volume_24h") for s in snaps]
    vols = [v for v in vols if v is not None and v > 0]
    if len(vols) < 2:
        return None
    mean_v = statistics.mean(vols)
    if mean_v <= 0:
        return None
    cv = statistics.pstdev(vols) / mean_v
    c = _curve(curves or bell_curves(None), "volume_cv")
    return bell_score(cv, **c)


def listing_age_score_days(
    age_days: int | None,
    curves: dict[str, dict[str, float]] | None = None,
) -> float | None:
    if age_days is None:
        return None
    c = _curve(curves or bell_curves(None), "listing_age")
    return bell_score(float(age_days), **c)


def price_momentum_score_from_change(
    change_pct: float | None,
    curves: dict[str, dict[str, float]] | None = None,
) -> float | None:
    if change_pct is None:
        return None
    c = _curve(curves or bell_curves(None), "price_momentum")
    return bell_score(change_pct, **c)


def normalize_hot_days(days: int, *, max_days: int = 14) -> float:
    return min(1.0, max(0.0, days / max_days))


def normalize_acceleration(ratio: float | None) -> float | None:
    if ratio is None or ratio <= 0:
        return None
    capped = min(ratio, 3.0)
    if capped >= 1.0:
        return 0.5 + (capped - 1.0) / 4.0
    return capped * 0.5


def normalize_growth(
    growth_pct: float | None,
    curves: dict[str, dict[str, float]] | None = None,
) -> float | None:
    if growth_pct is None:
        return None
    c = _curve(curves or bell_curves(None), "holders_growth")
    return bell_score(growth_pct, **c)


def load_hot_sectors(config: dict[str, Any]) -> dict[str, float]:
    """Optional symbol->score map from config hot_sectors."""
    raw = fp_config(config).get("hot_sectors") or {}
    return {str(k).upper(): float(v) for k, v in raw.items()}


def binance_action_score(conn, token_id: int, *, days: int = 14) -> float | None:
    since = cutoff_iso(days=days)
    rows = conn.execute(
        """
        SELECT event_type FROM events
        WHERE token_id = ? AND event_time >= ?
        """,
        (token_id, since),
    ).fetchall()
    hits = sum(1 for r in rows if r["event_type"] in BINANCE_ACTION_EVENTS)
    if hits == 0:
        return 0.0
    return min(1.0, hits * 0.35)


def compute_hot_days(
    token_id: int,
    daily_volumes: dict[str, dict[int, float]],
    *,
    threshold: float,
) -> int:
    count = 0
    for day, vol_map in daily_volumes.items():
        vol = vol_map.get(token_id)
        if vol is None:
            continue
        values = list(vol_map.values())
        rp = rank_pct(values, vol)
        if rp is not None and rp >= threshold:
            count += 1
    return count


def build_daily_volume_map(
    token_histories: dict[int, list],
) -> dict[str, dict[int, float]]:
    daily: dict[str, dict[int, float]] = defaultdict(dict)
    for token_id, snaps in token_histories.items():
        for day, snap in snapshots_by_day(snaps).items():
            vol = snapshot_value(snap, "volume_24h")
            if vol is not None:
                daily[day][token_id] = vol
    return daily


def token_age_days(listing_time_ms: int | None, *, as_of: datetime | None = None) -> int | None:
    if not listing_time_ms:
        return None
    as_of = as_of or datetime.now(tz=APP_TZ)
    listed = datetime.fromtimestamp(listing_time_ms / 1000, tz=APP_TZ)
    return (as_of - listed).days


def compute_token_features(
    token_row,
    history: list,
    *,
    daily_volumes: dict[str, dict[int, float]],
    hot_threshold: float,
    hot_sectors: dict[str, float],
    conn=None,
    cross_volume_24h: list[float] | None = None,
    cross_volume_7d_median: list[float] | None = None,
    cross_holders: list[float] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    curves = bell_curves(config)
    token_id = int(token_row["id"])
    latest = history[-1] if history else None
    week_snaps = history[-7:] if len(history) >= 7 else history
    prior_snaps = history[-14:-7] if len(history) >= 14 else history[: max(0, len(history) - 7)]

    vol_24h = snapshot_value(latest, "volume_24h") if latest else None
    holders = snapshot_value(latest, "holders") if latest else None
    price_now = snapshot_value(latest, "price") if latest else None
    price_7d = snapshot_value(history[0], "price") if history else None

    vol_7d_med = median_volume(week_snaps)
    vol_prior_med = median_volume(prior_snaps)
    accel_ratio = (vol_7d_med / vol_prior_med) if vol_7d_med and vol_prior_med and vol_prior_med > 0 else None

    hot_days = compute_hot_days(token_id, daily_volumes, threshold=hot_threshold)
    vol_pct = rank_pct(cross_volume_24h or [], vol_24h)
    vol7_pct = rank_pct(cross_volume_7d_median or [], vol_7d_med)
    holders_pct = rank_pct(cross_holders or [], holders)

    vol_change_7d = pct_change(price_7d, price_now)
    holder_growth = None
    if history:
        h_old = snapshot_value(history[0], "holders")
        h_new = snapshot_value(latest, "holders") if latest else None
        holder_growth = pct_change(h_old, h_new)

    vol_pct_raw = price_volatility_pct(week_snaps)
    vol_rank_curve = _curve(curves, "volatility_rank")
    vol_score = (
        bell_score(vol_pct_raw, **vol_rank_curve)
        if vol_pct_raw is not None
        else None
    )

    age_days = token_age_days(token_row["listing_time"])
    listing_score = listing_age_score_days(age_days, curves)
    cv_score = volume_cv_score(week_snaps, curves)
    momentum = price_momentum_score_from_change(vol_change_7d, curves)

    sector_score = hot_sectors.get(str(token_row["symbol"]).upper())
    action_score = binance_action_score(conn, token_id) if conn is not None else None

    raw = {
        "volume_24h": vol_24h,
        "volume_7d_median": vol_7d_med,
        "hot_days_14d": hot_days,
        "holders": holders,
        "volume_acceleration_14d": accel_ratio,
        "holders_growth_7d": holder_growth,
        "price_change_7d": vol_change_7d,
        "volatility_pct_raw": vol_pct_raw,
        "listing_age_days": age_days,
    }

    normalized = {
        "volume_24h_rank_pct": (vol_pct / 100.0) if vol_pct is not None else None,
        "volume_7d_median_rank_pct": (vol7_pct / 100.0) if vol7_pct is not None else None,
        "hot_days_14d": normalize_hot_days(hot_days),
        "holders_rank_pct": (holders_pct / 100.0) if holders_pct is not None else None,
        "volume_acceleration_14d": normalize_acceleration(accel_ratio),
        "holders_growth_7d": normalize_growth(holder_growth, curves),
        "volatility_score": vol_score,
        "listing_age_score": listing_score,
        "volume_7d_cv_score": cv_score,
        "price_momentum_score": momentum,
        "alpha_rank_trend": None,
        "hot_sector": sector_score,
        "binance_action_score": action_score,
    }

    return {"raw": raw, "normalized": normalized}


def build_stored_features(feat: dict[str, Any]) -> dict[str, Any]:
    """Persist display-friendly feature values (ranks 0-100, scores 0-100, raw counts/ratios)."""
    raw = feat["raw"]
    norm = feat["normalized"]
    stored: dict[str, Any] = {}

    for key in ("volume_24h_rank_pct", "volume_7d_median_rank_pct", "holders_rank_pct"):
        val = norm.get(key)
        stored[key] = round(float(val) * 100, 2) if val is not None else None

    for key in (
        "volatility_score",
        "listing_age_score",
        "volume_7d_cv_score",
        "price_momentum_score",
        "hot_sector",
        "binance_action_score",
    ):
        val = norm.get(key)
        stored[key] = round(float(val) * 100, 2) if val is not None else None

    stored["hot_days_14d"] = raw.get("hot_days_14d")
    stored["volume_acceleration_14d"] = raw.get("volume_acceleration_14d")
    stored["holders_growth_7d"] = raw.get("holders_growth_7d")
    stored["volume_24h"] = raw.get("volume_24h")
    stored["listing_age_days"] = raw.get("listing_age_days")
    return stored

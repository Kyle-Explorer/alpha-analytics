from __future__ import annotations

from typing import Any

def fp_config(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("futures_probability") or {}


def default_weights(config: dict[str, Any]) -> dict[str, dict[str, float]]:
    cfg = fp_config(config)
    raw = cfg.get("default_weights") or {}
    return {
        "S": {k: float(v) for k, v in (raw.get("S") or {}).items()},
        "A": {k: float(v) for k, v in (raw.get("A") or {}).items()},
        "B": {k: float(v) for k, v in (raw.get("B") or {}).items()},
    }


def level_thresholds(config: dict[str, Any]) -> dict[str, float]:
    cfg = fp_config(config)
    raw = cfg.get("level_thresholds") or {}
    return {
        "very_high": float(raw.get("very_high", 80)),
        "high": float(raw.get("high", 65)),
        "medium": float(raw.get("medium", 45)),
    }


def hot_day_threshold(config: dict[str, Any]) -> float:
    return float(fp_config(config).get("hot_day_rank_pct_threshold", 80))


def min_backtest_samples(config: dict[str, Any]) -> int:
    fp = fp_config(config)
    bt = config.get("backtest") or {}
    return int(fp.get("min_backtest_samples") or bt.get("min_samples") or 5)


def min_weight_optimize_samples(config: dict[str, Any]) -> int:
    fp = fp_config(config)
    return int(fp.get("min_weight_optimize_samples") or 20)


DEFAULT_BELL_CURVES: dict[str, dict[str, float]] = {
    "volume_cv": {"low": 0.05, "peak_start": 0.15, "peak_end": 0.55, "high": 1.5},
    "listing_age": {"low": 0, "peak_start": 7, "peak_end": 60, "high": 240},
    "price_momentum": {"low": -80, "peak_start": -20, "peak_end": 80, "high": 300},
    "holders_growth": {"low": -30, "peak_start": 0, "peak_end": 40, "high": 200},
    "volatility_rank": {"low": 0, "peak_start": 20, "peak_end": 80, "high": 200},
}

DEFAULT_SCORE_PENALTIES: dict[str, dict[str, float]] = {
    "weak_price_momentum": {"feature_threshold": 0.15, "points": 5},
    "extreme_volatility": {"feature_threshold": 0.1, "points": 3},
}


def _merge_curve_defaults(
    raw: dict[str, Any] | None,
) -> dict[str, dict[str, float]]:
    merged: dict[str, dict[str, float]] = {}
    for name, defaults in DEFAULT_BELL_CURVES.items():
        override = (raw or {}).get(name) or {}
        merged[name] = {**defaults, **{k: float(v) for k, v in override.items()}}
    return merged


def bell_curves(config: dict[str, Any] | None) -> dict[str, dict[str, float]]:
    if not config:
        return _merge_curve_defaults(None)
    return _merge_curve_defaults(fp_config(config).get("bell_curves"))


def score_penalties(config: dict[str, Any] | None) -> dict[str, dict[str, float]]:
    raw = fp_config(config).get("penalties") if config else {}
    merged: dict[str, dict[str, float]] = {}
    for name, defaults in DEFAULT_SCORE_PENALTIES.items():
        override = (raw or {}).get(name) or {}
        merged[name] = {**defaults, **{k: float(v) for k, v in override.items()}}
    return merged


from __future__ import annotations

from datetime import timedelta

import pandas as pd

from db.timezone import parse_ts

# 显示范围 = 刻度 × 384（K 线风格固定 384 根）
CHART_BAR_COUNT = 384

CHART_TIMEFRAMES: dict[str, dict] = {
    "1m": {"pandas_rule": "1min", "delta": timedelta(minutes=1), "label": "1分钟"},
    "5m": {"pandas_rule": "5min", "delta": timedelta(minutes=5), "label": "5分钟"},
    "15m": {"pandas_rule": "15min", "delta": timedelta(minutes=15), "label": "15分钟"},
    "30m": {"pandas_rule": "30min", "delta": timedelta(minutes=30), "label": "30分钟"},
    "2h": {"pandas_rule": "2h", "delta": timedelta(hours=2), "label": "2小时"},
    "4h": {"pandas_rule": "4h", "delta": timedelta(hours=4), "label": "4小时"},
    "12h": {"pandas_rule": "12h", "delta": timedelta(hours=12), "label": "12小时"},
    "1d": {"pandas_rule": "1D", "delta": timedelta(days=1), "label": "1天"},
    "1w": {"pandas_rule": "1W", "delta": timedelta(days=7), "label": "1周"},
    "1M": {"pandas_rule": "1ME", "delta": timedelta(days=30), "label": "1月"},
}

DEFAULT_CHART_TIMEFRAME = "15m"

# Spot klines are stored at 1h; finer chart timeframes cannot show true sub-hour bars.
SPOT_KLINE_SOURCE_INTERVAL = "1h"
SPOT_FINE_TIMEFRAMES = frozenset({"1m", "5m", "15m", "30m"})


def normalize_timeframe(timeframe: str) -> str:
    if timeframe in CHART_TIMEFRAMES:
        return timeframe
    return DEFAULT_CHART_TIMEFRAME


def max_history_days() -> int:
    """Longest lookback needed across all timeframe × 384 bars."""
    max_days = 0.0
    for cfg in CHART_TIMEFRAMES.values():
        days = cfg["delta"].total_seconds() / 86400 * CHART_BAR_COUNT
        max_days = max(max_days, days)
    return int(max_days) + 2


def timeframe_caption(timeframe: str) -> str:
    cfg = CHART_TIMEFRAMES[normalize_timeframe(timeframe)]
    total = cfg["delta"] * CHART_BAR_COUNT
    days = total.total_seconds() / 86400
    if days >= 365:
        years = days / 365
        range_text = f"最近 {years:.1f} 年" if years >= 2 else f"最近 {days:g} 天"
    elif days >= 1:
        range_text = f"最近 {days:g} 天"
    else:
        range_text = f"最近 {int(total.total_seconds() // 60)} 分钟"
    return f"刻度 {cfg['label']} · {range_text} · 共 {CHART_BAR_COUNT} 根"


def spot_timeframe_caption(timeframe: str) -> str:
    base = timeframe_caption(timeframe)
    if normalize_timeframe(timeframe) in SPOT_FINE_TIMEFRAMES:
        return f"{base} · 现货价格源自 {SPOT_KLINE_SOURCE_INTERVAL} K 线，细刻度为插值展示"
    return base


def prepare_chart_dataframe(df: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Filter to fixed bar window and resample snapshots to K-line-style buckets."""
    if df.empty:
        return df

    work = df.copy()
    work["captured_at"] = work["captured_at"].map(lambda ts: parse_ts(ts))
    work = work.dropna(subset=["captured_at"]).sort_values("captured_at")
    if work.empty:
        return work

    cfg = CHART_TIMEFRAMES.get(normalize_timeframe(timeframe))
    if not cfg:
        return work

    end = work["captured_at"].max()
    start = end - cfg["delta"] * CHART_BAR_COUNT
    work = work[work["captured_at"] >= start].copy()
    if work.empty:
        return work

    indexed = work.set_index("captured_at")
    numeric_cols = [
        c
        for c in indexed.columns
        if c
        not in {
            "token_id",
            "alpha_id",
            "symbol",
            "name",
            "chain_id",
            "contract_address",
            "source_type",
            "captured_at",
        }
    ]
    resampled = indexed[numeric_cols].resample(cfg["pandas_rule"]).last()
    resampled = resampled.dropna(how="all")
    # Price-only backfill keeps 15m buckets alive with top10/holders/funding
    # empty. Carry last known values so every panel stays a continuous line
    # (same as the old chart when no intermediate points existed).
    carry_cols = (
        "price",
        "volume_24h",
        "top10_pct",
        "holders",
        "dev_pct",
        "smart_money_pct",
        "kol_pct",
        "pro_pct",
        "funding_rate",
        "last_funding_rate",
        "funding_interval_hours",
        "futures_open_interest",
        "futures_ls_account_ratio",
        "futures_ls_position_ratio",
    )
    for col in carry_cols:
        if col in resampled.columns:
            resampled[col] = resampled[col].ffill()
    resampled = resampled.reset_index()
    if len(resampled) > CHART_BAR_COUNT:
        resampled = resampled.tail(CHART_BAR_COUNT).reset_index(drop=True)
    return resampled

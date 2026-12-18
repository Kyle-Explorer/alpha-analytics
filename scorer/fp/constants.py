from __future__ import annotations

META_WEIGHTS_KEY = "futures_probability_weights"
META_FP_BACKTEST = "futures_probability_backtest_latest"
META_FP_BACKTEST_AT = "futures_probability_backtest_last_run_at"

S_FEATURES = (
    "volume_24h_rank_pct",
    "volume_7d_median_rank_pct",
    "hot_days_14d",
    "holders_rank_pct",
    "volume_acceleration_14d",
)
A_FEATURES = (
    "holders_growth_7d",
    "volatility_score",
    "listing_age_score",
    "volume_7d_cv_score",
)
B_FEATURES = (
    "price_momentum_score",
    "alpha_rank_trend",
    "hot_sector",
    "binance_action_score",
)

BINANCE_ACTION_EVENTS = {
    "mul_point_boost",
    "spot_listed",
    "tge_started",
    "airdrop_live",
}

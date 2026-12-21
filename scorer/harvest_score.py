from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.models import get_db, load_config
from db.util_math import pct_change
from db.timezone import cutoff_iso, now_iso


PHASE_ACCUMULATION = "accumulation"
PHASE_HARVEST = "harvest"
PHASE_DISTRIBUTION = "distribution"
PHASE_UNKNOWN = "unknown"

BOARD_SNAPSHOT_FIELDS = """
    s.top10_pct, s.price, s.holders, s.market_cap, s.fdv, s.circulation_rate,
    s.percent_change_24h, s.has_futures, s.mul_point, s.dev_pct, s.smart_money_pct,
    s.liquidity, s.volume_24h, s.funding_rate, s.funding_interval_hours,
    s.futures_open_interest, s.futures_ls_account_ratio, s.futures_ls_position_ratio,
    s.listing_cex, s.captured_at,
    t.alpha_listed_at, t.spot_listed_at, t.futures_listed_at
"""


def _as_dict(row: Any) -> dict[str, Any]:
    """sqlite3.Row has no .get(); normalize at scoring boundaries."""
    return dict(row) if not isinstance(row, dict) else row


def _harvest_score_cfg(strategy: dict[str, Any]) -> dict[str, Any]:
    return strategy.get("harvest_score") or {}


def _cfg_float(cfg: dict[str, Any], key: str, default: float) -> float:
    val = cfg.get(key)
    return float(val) if val is not None else default


def _cfg_int(cfg: dict[str, Any], key: str, default: int) -> int:
    val = cfg.get(key)
    return int(val) if val is not None else default


def _funding_interval_bonus_map(cfg: dict[str, Any]) -> dict[int, float]:
    raw = cfg.get("funding_interval_bonus") or {1: 15, 2: 10, 4: 6, 8: 3}
    return {int(k): float(v) for k, v in raw.items()}


def get_week_snapshots(conn, token_id: int) -> list:
    since = cutoff_iso(days=7)
    return conn.execute(
        """
        SELECT * FROM snapshots
        WHERE token_id = ?
          AND captured_at >= ?
        ORDER BY captured_at ASC
        """,
        (token_id, since),
    ).fetchall()


def top10_score_factor(
    top10_pct: float | None,
    top10_min: float,
    factor_min: float = 0.25,
) -> float:
    """Scale harvest score by control level; never zero for low but non-null top10."""
    if top10_pct is None:
        return factor_min
    if top10_pct >= top10_min:
        return 1.0
    if top10_pct <= 0:
        return factor_min
    ratio = top10_pct / top10_min
    return factor_min + (1.0 - factor_min) * ratio


def _week_price_change(week_snaps: list) -> float | None:
    if len(week_snaps) < 2 or not week_snaps[0]["price"] or not week_snaps[-1]["price"]:
        return None
    return pct_change(week_snaps[0]["price"], week_snaps[-1]["price"])


def _week_oi_change(week_snaps: list) -> float | None:
    ois = [
        s.get("futures_open_interest")
        for s in week_snaps
        if s.get("futures_open_interest") is not None
    ]
    if len(ois) < 2:
        return None
    return pct_change(float(ois[0]), float(ois[-1]))


def _funding_signal(
    latest: dict[str, Any],
    week_snaps: list,
    strategy: dict[str, Any],
) -> bool:
    funding_rate = latest.get("funding_rate")
    if funding_rate is None:
        return False

    interval = latest.get("funding_interval_hours")
    extreme_rate = strategy.get("funding_extreme_negative_rate", -0.0088)
    one_hour_rate = strategy.get("funding_one_hour_alert_rate", -0.005)
    harvest_interval = strategy.get("funding_harvest_interval_hours", 4)
    price_surge = strategy.get("price_weekly_surge_pct", 100.0)
    price_change = _week_price_change(week_snaps)

    if interval and funding_rate <= extreme_rate and interval <= harvest_interval:
        return True
    if funding_rate <= one_hour_rate and interval == 1:
        return True
    if price_change is not None and price_change >= price_surge * 0.3 and funding_rate < 0:
        return True
    return False


def _position_reinforced_signal(
    latest: dict[str, Any],
    week_snaps: list,
    strategy: dict[str, Any],
) -> bool:
    """Negative funding plus OI surge or crowded long/short positioning."""
    funding_rate = latest.get("funding_rate")
    if funding_rate is None or funding_rate >= 0:
        return False

    oi_change = _week_oi_change(week_snaps)
    oi_surge = strategy.get("futures_oi_surge_pct", 30.0)
    if oi_change is not None and oi_change >= oi_surge:
        return True

    ls_acc = latest.get("futures_ls_account_ratio")
    ls_pos = latest.get("futures_ls_position_ratio")
    acc_high = strategy.get("futures_ls_account_high", 2.0)
    pos_high = strategy.get("futures_ls_position_high", 2.0)
    if ls_acc is not None and float(ls_acc) >= acc_high:
        return True
    if ls_pos is not None and float(ls_pos) >= pos_high:
        return True

    interval = latest.get("funding_interval_hours")
    harvest_interval = strategy.get("funding_harvest_interval_hours", 4)
    alert_rate = strategy.get("funding_negative_alert_rate", -0.005)
    if interval and interval <= harvest_interval and funding_rate <= alert_rate:
        return True
    return False


def _is_harvest_signal(latest, week_snaps: list, strategy: dict[str, Any]) -> bool:
    if latest.get("has_futures") != 1:
        return False
    if latest.get("top10_pct") is None or latest["top10_pct"] < strategy.get("top10_min_pct", 95.0):
        return False
    return _funding_signal(latest, week_snaps, strategy) or _position_reinforced_signal(
        latest, week_snaps, strategy
    )


def determine_phase(latest, week_snaps: list, strategy: dict[str, Any]) -> str:
    top10_min = strategy.get("top10_min_pct", 95.0)
    weekly_drop = strategy.get("top10_weekly_drop_alert_pct", 5.0)
    holders_surge = strategy.get("holders_weekly_surge_pct", 20.0)

    if latest["top10_pct"] is None:
        return PHASE_UNKNOWN

    top10_values = [s["top10_pct"] for s in week_snaps if s["top10_pct"] is not None]
    if top10_values and (top10_values[-1] - top10_values[0]) <= -weekly_drop:
        return PHASE_DISTRIBUTION

    if len(week_snaps) >= 2:
        first, last = week_snaps[0], week_snaps[-1]
        holder_change = pct_change(first["holders"], last["holders"])
        top10_fell = (
            first["top10_pct"] is not None
            and last["top10_pct"] is not None
            and last["top10_pct"] < first["top10_pct"] - 1
        )
        if holder_change is not None and holder_change >= holders_surge and top10_fell:
            return PHASE_DISTRIBUTION

    if latest["top10_pct"] >= top10_min:
        if _is_harvest_signal(latest, week_snaps, strategy):
            return PHASE_HARVEST
        return PHASE_ACCUMULATION

    return PHASE_UNKNOWN


def _funding_score_bonus(latest, strategy: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    details: dict[str, Any] = {}
    if latest.get("has_futures") != 1:
        return 0.0, details

    hs = _harvest_score_cfg(strategy)
    bonus = 0.0
    funding_rate = latest.get("funding_rate")
    interval = latest.get("funding_interval_hours")
    if funding_rate is not None and funding_rate < 0:
        cap = _cfg_float(hs, "negative_funding_rate_cap", 20.0)
        mult = _cfg_float(hs, "negative_funding_rate_multiplier", 1000.0)
        bonus += min(abs(funding_rate) * mult, cap)
        details["negative_funding"] = round(funding_rate, 6)

    interval_bonus = _funding_interval_bonus_map(hs).get(int(interval), 0) if interval else 0
    if interval_bonus:
        bonus += interval_bonus
        details["funding_interval_hours"] = interval

    alert_rate = strategy.get("funding_negative_alert_rate", -0.005)
    if funding_rate is not None and funding_rate <= alert_rate:
        details["funding_alert"] = True
    return bonus, details


def _position_metrics_bonus(
    latest: dict[str, Any],
    week_snaps: list,
    strategy: dict[str, Any],
) -> tuple[float, dict[str, Any]]:
    details: dict[str, Any] = {}
    if latest.get("has_futures") != 1:
        return 0.0, details

    hs = _harvest_score_cfg(strategy)
    bonus = 0.0
    oi_change = _week_oi_change(week_snaps)
    oi_surge = strategy.get("futures_oi_surge_pct", 30.0)
    if oi_change is not None and oi_change >= oi_surge * 0.5:
        add = min(
            oi_change / _cfg_float(hs, "oi_bonus_divisor", 5.0),
            _cfg_float(hs, "oi_bonus_cap", 12.0),
        )
        bonus += add
        details["oi_change_7d_pct"] = round(oi_change, 2)

    ls_acc = latest.get("futures_ls_account_ratio")
    ls_pos = latest.get("futures_ls_position_ratio")
    acc_high = strategy.get("futures_ls_account_high", 2.0)
    pos_high = strategy.get("futures_ls_position_high", 2.0)
    if ls_acc is not None:
        ls_acc = float(ls_acc)
        if ls_acc >= acc_high:
            bonus += _cfg_float(hs, "ls_account_crowded_bonus", 8.0)
            details["ls_account_crowded"] = round(ls_acc, 4)
        elif ls_acc <= strategy.get("futures_ls_account_low", 0.5):
            bonus -= _cfg_float(hs, "ls_account_low_penalty", 4.0)
            details["ls_account_low"] = round(ls_acc, 4)
    if ls_pos is not None and float(ls_pos) >= pos_high:
        bonus += _cfg_float(hs, "ls_position_crowded_bonus", 6.0)
        details["ls_position_crowded"] = round(float(ls_pos), 4)

    funding_rate = latest.get("funding_rate")
    if (
        funding_rate is not None
        and funding_rate < 0
        and oi_change is not None
        and oi_change >= oi_surge
        and details.get("ls_account_crowded")
    ):
        bonus += _cfg_float(hs, "funding_oi_ls_divergence_bonus", 5.0)
        details["funding_oi_ls_divergence"] = True

    return bonus, details


def compute_harvest_score(latest, week_snaps: list, strategy: dict[str, Any]) -> dict[str, Any]:
    top10_min = strategy.get("top10_min_pct", 95.0)
    factor_min = strategy.get("top10_score_factor_min", 0.25)
    stable_vol = strategy.get("top10_stable_volatility_pct", 1.0)
    weekly_drop = strategy.get("top10_weekly_drop_alert_pct", 5.0)
    holders_surge = strategy.get("holders_weekly_surge_pct", 20.0)
    extreme_rate = strategy.get("funding_extreme_negative_rate", -0.0088)

    score = 0.0
    details: dict[str, Any] = {}
    hs = _harvest_score_cfg(strategy)
    phase = determine_phase(latest, week_snaps, strategy)
    top10_factor = top10_score_factor(latest.get("top10_pct"), top10_min, factor_min)
    details["top10_factor"] = round(top10_factor, 4)

    top10_values = [s["top10_pct"] for s in week_snaps if s["top10_pct"] is not None]
    volatility = (max(top10_values) - min(top10_values)) if len(top10_values) >= 2 else 0.0
    week_top10_delta = (top10_values[-1] - top10_values[0]) if len(top10_values) >= 2 else 0.0
    price_change = _week_price_change(week_snaps)

    if latest.get("top10_pct") is not None and latest["top10_pct"] >= top10_min and volatility <= stable_vol:
        score += _cfg_float(hs, "stable_control_points", 30.0)
        details["stable_control"] = True

    if week_top10_delta >= -0.5:
        score += _cfg_float(hs, "top10_not_declining_points", 20.0)
        details["top10_not_declining"] = week_top10_delta

    if latest["has_futures"] == 1:
        score += _cfg_float(hs, "has_futures_points", 10.0)
        details["has_futures"] = True

    funding_bonus, funding_details = _funding_score_bonus(latest, strategy)
    score += funding_bonus
    details.update(funding_details)

    position_bonus, position_details = _position_metrics_bonus(latest, week_snaps, strategy)
    score += position_bonus
    details.update(position_details)

    if price_change is not None and 10 <= price_change <= 300:
        max_pts = _cfg_float(hs, "price_momentum_max_points", 15.0)
        score += min(price_change / 10, max_pts)
        details["price_change_7d"] = round(price_change, 2)

    if len(week_snaps) >= 2:
        holder_change = pct_change(week_snaps[0]["holders"], week_snaps[-1]["holders"])
        if holder_change is not None and 0 <= holder_change < holders_surge:
            score += _cfg_float(hs, "holder_stability_points", 10.0)
            details["holders_slow_growth"] = round(holder_change, 2)

    if latest["mul_point"] == 4:
        score += _cfg_float(hs, "mul_point_4x_bonus", 10.0)
        details["mul_point_4x"] = True

    if week_top10_delta <= -weekly_drop:
        score -= _cfg_float(hs, "distribution_penalty_points", 40.0)
        details["distribution_penalty"] = week_top10_delta

    if len(week_snaps) >= 2:
        holder_change = pct_change(week_snaps[0]["holders"], week_snaps[-1]["holders"])
        if holder_change is not None and holder_change >= holders_surge and week_top10_delta < 0:
            score -= _cfg_float(hs, "holder_surge_penalty_points", 30.0)
            details["holder_surge_penalty"] = holder_change

    funding_rate = latest.get("funding_rate")
    short_risk = int(
        latest.get("top10_pct") is not None
        and latest["top10_pct"] >= top10_min
        and week_top10_delta >= -1
        and latest.get("has_futures") == 1
        and funding_rate is not None
        and funding_rate <= extreme_rate
        and price_change is not None
        and price_change > 0
    )
    details["short_risk_label"] = "禁止做空区" if short_risk else ""

    if latest.get("top10_pct") is not None and latest["top10_pct"] < top10_min:
        details["top10_below_threshold"] = latest["top10_pct"]

    weighted = score * top10_factor
    return {
        "harvest_score": max(0.0, min(100.0, round(weighted, 2))),
        "phase": phase,
        "short_risk": short_risk,
        "details": details,
    }


def can_score_harvest(latest) -> bool:
    return latest["has_futures"] == 0 or (
        latest["has_futures"] == 1 and latest["funding_rate"] is not None
    )


def score_all_tokens(config_path: Path | None = None) -> int:
    config = load_config(config_path)
    db = get_db(config)
    strategy = config.get("strategy", {})
    scored_at = now_iso()
    count = 0

    with db.connect() as conn:
        latest_rows = db.get_latest_snapshots(conn)
        for row in latest_rows:
            latest = _as_dict(row)
            if not can_score_harvest(latest):
                continue
            week_snaps = [_as_dict(s) for s in get_week_snapshots(conn, latest["token_id"])]
            result = compute_harvest_score(latest, week_snaps, strategy)
            db.upsert_harvest_score(
                conn,
                {
                    "token_id": latest["token_id"],
                    "scored_at": scored_at,
                    "harvest_score": result["harvest_score"],
                    "phase": result["phase"],
                    "short_risk": result["short_risk"],
                    "details": result["details"],
                },
            )
            count += 1

    print(f"Scored {count} tokens.")
    return count


def get_harvest_board(conn, board: str, top10_min: float = 95.0) -> list:
    base_select = f"""
        SELECT hs.*, t.symbol, t.alpha_id, t.tier, t.tier_locked, t.collect_interval_minutes,
               t.source_type, {BOARD_SNAPSHOT_FIELDS.strip()}
        FROM latest_harvest_scores hs
        JOIN tokens t ON t.id = hs.token_id
        JOIN snapshots s ON s.token_id = hs.token_id
        JOIN (
            SELECT token_id, MAX(captured_at) AS max_captured_at
            FROM snapshots GROUP BY token_id
        ) latest ON latest.token_id = s.token_id
                AND latest.max_captured_at = s.captured_at
                AND (s.has_futures = 0 OR (s.has_futures = 1 AND s.funding_rate IS NOT NULL))
    """

    if board == "harvest":
        return conn.execute(
            f"""
            {base_select}
            WHERE hs.phase = 'harvest'
              AND s.has_futures = 1
              AND s.top10_pct >= ?
            ORDER BY hs.harvest_score DESC, s.top10_pct DESC
            LIMIT 50
            """,
            (top10_min,),
        ).fetchall()

    if board == "distribution":
        return conn.execute(
            f"""
            {base_select}
            WHERE hs.phase = 'distribution'
              AND s.top10_pct >= ?
            ORDER BY s.top10_pct DESC
            LIMIT 50
            """,
            (top10_min - 3,),
        ).fetchall()

    if board == "new_control":
        return conn.execute(
            f"""
            {base_select}
            WHERE s.top10_pct >= ?
              AND (s.has_futures = 1 OR s.mul_point = 4)
              AND hs.phase IN ('accumulation', 'harvest')
            ORDER BY hs.scored_at DESC, hs.harvest_score DESC
            LIMIT 50
            """,
            (top10_min,),
        ).fetchall()

    return []


def main() -> None:
    parser = argparse.ArgumentParser(description="Compute harvest scores")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    score_all_tokens(args.config)


if __name__ == "__main__":
    main()

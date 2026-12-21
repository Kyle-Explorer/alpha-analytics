from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol

from collector.daily_report_validation import ESTABLISHED_BINANCE_FUTURES_BASES
from db.util_math import pct_change


class DatabaseLike(Protocol):
    def insert_event(self, conn, event: dict[str, Any]) -> None: ...
    def event_exists_recent(
        self, conn, token_id: int, event_type: str, hours: int = 24
    ) -> bool: ...
    def set_listing_date_if_empty(
        self, conn, token_id: int, field: str, iso_ts: str | None
    ) -> None: ...


@dataclass
class DetectionContext:
    db: DatabaseLike
    conn: Any
    token_row: Any
    strategy: dict[str, Any]
    latest: Any
    previous: Any
    week_snaps: list
    symbol: str
    token_id: int


Detector = Callable[[DetectionContext], list[str]]


def emit_event(
    ctx: DetectionContext,
    event_type: str,
    title: str,
    metadata: dict | None = None,
) -> None:
    if ctx.db.event_exists_recent(ctx.conn, ctx.token_id, event_type, hours=12):
        return
    from db.timezone import now_iso

    ctx.db.insert_event(
        ctx.conn,
        {
            "token_id": ctx.token_id,
            "event_type": event_type,
            "event_time": now_iso(),
            "title": title,
            "source": "auto",
            "metadata": metadata,
        },
    )


def token_had_futures_before(conn, token_id: int, before_captured_at: str) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM snapshots
        WHERE token_id = ? AND captured_at < ? AND has_futures = 1
        LIMIT 1
        """,
        (token_id, before_captured_at),
    ).fetchone()
    return row is not None


def token_had_spot_before(conn, token_id: int, before_captured_at: str) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM snapshots
        WHERE token_id = ? AND captured_at < ? AND listing_cex = 1
        LIMIT 1
        """,
        (token_id, before_captured_at),
    ).fetchone()
    return row is not None


def spot_listed_already_recorded(conn, token_id: int) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ? AND event_type = 'spot_listed'
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    return row is not None


def futures_listed_already_recorded(conn, token_id: int) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ? AND event_type = 'futures_listed'
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    return row is not None


def detect_mul_point_boost(ctx: DetectionContext) -> list[str]:
    if ctx.previous["mul_point"] != ctx.latest["mul_point"] and ctx.latest["mul_point"] == 4:
        title = (
            f"{ctx.symbol}: 4倍积分活动开启 "
            f"(mulPoint {ctx.previous['mul_point']}→4)"
        )
        emit_event(ctx, "mul_point_boost", title, {"mul_point": 4})
        return [title]
    return []


def detect_spot_listed(ctx: DetectionContext) -> list[str]:
    if not (
        ctx.previous["listing_cex"] == 0
        and ctx.latest["listing_cex"] == 1
        and int(ctx.token_row["is_spot_only"] or 0) == 0
        and (ctx.token_row["source_type"] or "") != "spot_universe"
        and not token_had_spot_before(ctx.conn, ctx.token_id, ctx.latest["captured_at"])
        and not spot_listed_already_recorded(ctx.conn, ctx.token_id)
    ):
        return []
    title = f"{ctx.symbol}: Alpha 上现货"
    emit_event(ctx, "spot_listed", title)
    ctx.db.set_listing_date_if_empty(
        ctx.conn, ctx.token_id, "spot_listed_at", ctx.latest["captured_at"]
    )
    return [title]


def detect_futures_listed(ctx: DetectionContext) -> list[str]:
    if any(dict(row).get("snapshot_source") == "live_no_futures_catalog"
           for row in (ctx.latest, ctx.previous)):
        return []
    if not (
        ctx.previous["has_futures"] == 0
        and ctx.latest["has_futures"] == 1
        and int(ctx.token_row["is_spot_only"] or 0) == 0
        and ctx.symbol.upper() not in ESTABLISHED_BINANCE_FUTURES_BASES
        and not token_had_futures_before(ctx.conn, ctx.token_id, ctx.latest["captured_at"])
        and not futures_listed_already_recorded(ctx.conn, ctx.token_id)
    ):
        return []
    title = f"{ctx.symbol}: 上合约 — 空头通道打开，收割期可能启动"
    emit_event(ctx, "futures_listed", title)
    ctx.db.set_listing_date_if_empty(
        ctx.conn, ctx.token_id, "futures_listed_at", ctx.latest["captured_at"]
    )
    return [title]


def detect_tge_started(ctx: DetectionContext) -> list[str]:
    if ctx.previous["online_tge"] == 0 and ctx.latest["online_tge"] == 1:
        title = f"{ctx.symbol}: TGE 开始"
        emit_event(ctx, "tge_started", title)
        return [title]
    return []


def detect_airdrop_live(ctx: DetectionContext) -> list[str]:
    if ctx.previous["online_airdrop"] == 0 and ctx.latest["online_airdrop"] == 1:
        title = f"{ctx.symbol}: 空投活动上线"
        emit_event(ctx, "airdrop_live", title)
        return [title]
    return []


def detect_top10_single_drop(ctx: DetectionContext) -> list[str]:
    drop_alert = ctx.strategy.get("top10_drop_alert_pct", 2.0)
    if ctx.latest["top10_pct"] is None or ctx.previous["top10_pct"] is None:
        return []
    delta = ctx.latest["top10_pct"] - ctx.previous["top10_pct"]
    if delta > -drop_alert:
        return []
    title = f"{ctx.symbol}: ⚠️ top10 单次下降 {abs(delta):.2f}% → 可能进入出货阶段"
    emit_event(
        ctx,
        "distribution_started",
        title,
        {"delta": delta, "top10_pct": ctx.latest["top10_pct"]},
    )
    return [title]


def detect_top10_weekly_patterns(ctx: DetectionContext) -> list[str]:
    if len(ctx.week_snaps) < 3:
        return []
    top10_min = ctx.strategy.get("top10_min_pct", 95.0)
    weekly_drop = ctx.strategy.get("top10_weekly_drop_alert_pct", 5.0)
    stable_vol = ctx.strategy.get("top10_stable_volatility_pct", 1.0)
    top10_values = [s["top10_pct"] for s in ctx.week_snaps if s["top10_pct"] is not None]
    if not top10_values:
        return []
    week_delta = top10_values[-1] - top10_values[0]
    volatility = max(top10_values) - min(top10_values)
    if week_delta <= -weekly_drop:
        title = f"{ctx.symbol}: ⚠️ 7日 top10 累计下降 {abs(week_delta):.2f}%"
        emit_event(
            ctx,
            "distribution_started",
            title,
            {"week_delta": week_delta},
        )
        return [title]
    if (
        len(top10_values) >= 3
        and min(top10_values) >= top10_min
        and volatility <= stable_vol
    ):
        shown = ctx.latest["top10_pct"]
        if shown is None:
            shown = top10_values[-1]
        title = f"{ctx.symbol}: 高度控盘维持中 (top10 {shown:.2f}%)"
        emit_event(
            ctx,
            "control_maintained",
            title,
            {"top10_pct": shown, "volatility": volatility},
        )
        return [title]
    return []


def detect_holder_diffusion(ctx: DetectionContext) -> list[str]:
    if len(ctx.week_snaps) < 2:
        return []
    holders_surge = ctx.strategy.get("holders_weekly_surge_pct", 20.0)
    first = ctx.week_snaps[0]
    last = ctx.week_snaps[-1]
    if not (first["holders"] and last["holders"]):
        return []
    holder_change = pct_change(first["holders"], last["holders"])
    top10_fell = (
        first["top10_pct"] is not None
        and last["top10_pct"] is not None
        and last["top10_pct"] < first["top10_pct"]
    )
    if holder_change is None or holder_change < holders_surge or not top10_fell:
        return []
    title = f"{ctx.symbol}: 扩散期确认 — 地址数 +{holder_change:.1f}% 且 top10 下降"
    emit_event(
        ctx,
        "distribution_started",
        title,
        {"holder_change": holder_change},
    )
    return [title]


def detect_harvest_active(ctx: DetectionContext) -> list[str]:
    if len(ctx.week_snaps) < 2:
        return []
    top10_min = ctx.strategy.get("top10_min_pct", 95.0)
    price_surge = ctx.strategy.get("price_weekly_surge_pct", 100.0)
    first = ctx.week_snaps[0]
    last = ctx.week_snaps[-1]
    if not (first["price"] and last["price"] and last["top10_pct"] is not None):
        return []
    price_change = pct_change(first["price"], last["price"])
    if price_change is None or price_change < price_surge or last["top10_pct"] < top10_min:
        return []
    title = (
        f"{ctx.symbol}: 空头收割期活跃 — 7日涨幅 {price_change:.1f}% "
        f"且 top10≥{top10_min}%"
    )
    emit_event(
        ctx,
        "harvest_active",
        title,
        {"price_change_7d": price_change, "top10_pct": last["top10_pct"]},
    )
    return [title]


EVENT_DETECTORS: list[Detector] = [
    detect_mul_point_boost,
    detect_spot_listed,
    detect_futures_listed,
    detect_tge_started,
    detect_airdrop_live,
    detect_top10_single_drop,
    detect_top10_weekly_patterns,
    detect_holder_diffusion,
    detect_harvest_active,
]

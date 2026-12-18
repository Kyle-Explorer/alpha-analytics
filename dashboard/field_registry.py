from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

FieldType = Literal["text", "number", "percent", "percent_decimal", "bool", "enum", "timestamp"]
TableScope = Literal["overview", "board", "both", "futures", "spot_universe"]
FormatKind = Literal["default", "compact_usd", "sig5", "timestamp", "percent", "percent_decimal", "funding_interval", "funding_rate_percent"]

NUMERIC_OPS = ("=", "!=", ">", ">=", "<", "<=", "between", "is empty", "is not empty")
TEXT_OPS = ("contains", "=", "!=", "is empty", "is not empty")
ENUM_OPS = ("=", "!=", "in", "is empty", "is not empty")
BOOL_OPS = ("=", "!=")
TIMESTAMP_OPS = ("after", "before", "between", "is empty", "is not empty")


@dataclass(frozen=True)
class FieldDef:
    key: str
    label_key: str
    field_type: FieldType
    tables: tuple[TableScope, ...]
    default_overview: bool = False
    default_board: bool = False
    default_futures: bool = False
    default_spot_universe: bool = False
    format_kind: FormatKind = "default"
    enum_key: str | None = None
    filter_ops: tuple[str, ...] = NUMERIC_OPS

    @property
    def in_overview(self) -> bool:
        return "overview" in self.tables or "both" in self.tables

    @property
    def in_board(self) -> bool:
        return "board" in self.tables or "both" in self.tables

    @property
    def in_futures(self) -> bool:
        return "futures" in self.tables or "both" in self.tables

    @property
    def in_spot_universe(self) -> bool:
        return "spot_universe" in self.tables or self.in_overview


FIELD_REGISTRY: dict[str, FieldDef] = {
    "symbol": FieldDef(
        "symbol",
        "symbol",
        "text",
        ("both", "futures"),
        True,
        True,
        default_futures=True,
        default_spot_universe=True,
        filter_ops=TEXT_OPS,
    ),
    "harvest_score": FieldDef("harvest_score", "harvest_score", "number", ("both",), True, True),
    "phase": FieldDef("phase", "phase", "enum", ("both",), True, True, enum_key="phase", filter_ops=ENUM_OPS),
    "top10_pct": FieldDef("top10_pct", "top10_pct", "percent", ("both",), True, True, format_kind="percent"),
    "top10_change_24h": FieldDef(
        "top10_change_24h", "top10_change_24h", "percent", ("both",), True, False, format_kind="percent"
    ),
    "holders": FieldDef("holders", "holders", "number", ("both",), True, True),
    "dev_pct": FieldDef("dev_pct", "dev_pct", "percent", ("both",), False, False, format_kind="percent"),
    "smart_money_pct": FieldDef(
        "smart_money_pct", "smart_money_pct", "percent", ("both",), False, False, format_kind="percent"
    ),
    "kol_pct": FieldDef("kol_pct", "kol_pct", "percent", ("both",), False, False, format_kind="percent"),
    "pro_pct": FieldDef("pro_pct", "pro_pct", "percent", ("both",), False, False, format_kind="percent"),
    "kol_holders": FieldDef("kol_holders", "kol_holders", "number", ("both",), False, False),
    "kyc_holder_count": FieldDef("kyc_holder_count", "kyc_holder_count", "number", ("both",), False, False),
    "price": FieldDef("price", "price", "number", ("both",), True, True, default_spot_universe=True, format_kind="sig5"),
    "percent_change_24h": FieldDef(
        "percent_change_24h", "percent_change_24h", "percent", ("both",), True, True, format_kind="percent"
    ),
    "market_cap": FieldDef(
        "market_cap", "market_cap", "number", ("both",), True, False, format_kind="compact_usd"
    ),
    "fdv": FieldDef("fdv", "fdv", "number", ("both",), False, False, format_kind="compact_usd"),
    "circulation_rate": FieldDef(
        "circulation_rate", "circulation_rate", "percent", ("both",), True, False, format_kind="percent"
    ),
    "volume_24h": FieldDef(
        "volume_24h",
        "volume_24h",
        "number",
        ("both", "futures"),
        False,
        False,
        default_futures=True,
        default_spot_universe=True,
        format_kind="compact_usd",
    ),
    "liquidity": FieldDef("liquidity", "liquidity", "number", ("both",), False, False, format_kind="compact_usd"),
    "has_futures": FieldDef(
        "has_futures",
        "has_futures",
        "bool",
        ("both",),
        True,
        True,
        default_spot_universe=True,
        enum_key="has_futures",
        filter_ops=BOOL_OPS,
    ),
    "funding_rate": FieldDef(
        "funding_rate",
        "funding_rate",
        "percent",
        ("both",),
        True,
        True,
        default_spot_universe=True,
        format_kind="funding_rate_percent",
    ),
    "last_funding_rate": FieldDef(
        "last_funding_rate",
        "last_funding_rate",
        "percent",
        ("both",),
        False,
        False,
        format_kind="funding_rate_percent",
    ),
    "funding_interval_hours": FieldDef(
        "funding_interval_hours",
        "funding_interval_hours",
        "number",
        ("both",),
        True,
        True,
        format_kind="funding_interval",
    ),
    "futures_open_interest": FieldDef(
        "futures_open_interest",
        "futures_open_interest",
        "number",
        ("both",),
        False,
        False,
        format_kind="compact_usd",
    ),
    "futures_ls_account_ratio": FieldDef(
        "futures_ls_account_ratio",
        "futures_ls_account_ratio",
        "number",
        ("both",),
        False,
        False,
    ),
    "futures_ls_position_ratio": FieldDef(
        "futures_ls_position_ratio",
        "futures_ls_position_ratio",
        "number",
        ("both",),
        False,
        False,
    ),
    "mul_point": FieldDef("mul_point", "mul_point", "number", ("both",), True, True),
    "listing_cex": FieldDef(
        "listing_cex", "listing_cex", "bool", ("overview",), True, False, enum_key="listing_cex", filter_ops=BOOL_OPS
    ),
    "alpha_listed_at": FieldDef(
        "alpha_listed_at",
        "alpha_listed_at",
        "timestamp",
        ("both", "futures"),
        False,
        False,
        format_kind="timestamp",
        filter_ops=TIMESTAMP_OPS,
    ),
    "spot_listed_at": FieldDef(
        "spot_listed_at",
        "spot_listed_at",
        "timestamp",
        ("both", "futures"),
        False,
        False,
        format_kind="timestamp",
        filter_ops=TIMESTAMP_OPS,
    ),
    "futures_listed_at": FieldDef(
        "futures_listed_at",
        "futures_listed_at",
        "timestamp",
        ("both", "futures"),
        False,
        False,
        format_kind="timestamp",
        filter_ops=TIMESTAMP_OPS,
    ),
    "short_risk": FieldDef(
        "short_risk", "short_risk", "bool", ("both",), True, True, enum_key="short_risk", filter_ops=BOOL_OPS
    ),
    "tier": FieldDef(
        "tier",
        "tier",
        "enum",
        ("both", "futures"),
        True,
        True,
        default_futures=True,
        default_spot_universe=True,
        enum_key="tier",
        filter_ops=ENUM_OPS,
    ),
    "source_type": FieldDef(
        "source_type", "source_type", "enum", ("overview",), True, False, enum_key="source_type", filter_ops=ENUM_OPS
    ),
    "captured_at": FieldDef(
        "captured_at",
        "captured_at",
        "timestamp",
        ("overview", "spot_universe"),
        True,
        False,
        default_spot_universe=True,
        format_kind="timestamp",
    ),
    "on_watchlist": FieldDef("on_watchlist", "on_watchlist", "bool", ("overview",), False, False, filter_ops=BOOL_OPS),
    "probability_score": FieldDef(
        "probability_score", "probability_score", "number", ("futures",), default_futures=True
    ),
    "probability_level": FieldDef(
        "probability_level",
        "probability_level",
        "enum",
        ("futures",),
        default_futures=True,
        enum_key="probability_level",
        filter_ops=ENUM_OPS,
    ),
    "volume_24h_rank_pct": FieldDef(
        "volume_24h_rank_pct", "volume_24h_rank_pct", "percent", ("futures",), default_futures=True, format_kind="percent"
    ),
    "volume_7d_median_rank_pct": FieldDef(
        "volume_7d_median_rank_pct",
        "volume_7d_median_rank_pct",
        "percent",
        ("futures",),
        default_futures=True,
        format_kind="percent",
    ),
    "hot_days_14d": FieldDef("hot_days_14d", "hot_days_14d", "number", ("futures",), default_futures=True),
    "holders_rank_pct": FieldDef(
        "holders_rank_pct", "holders_rank_pct", "percent", ("futures",), default_futures=True, format_kind="percent"
    ),
    "volume_acceleration_14d": FieldDef(
        "volume_acceleration_14d", "volume_acceleration_14d", "number", ("futures",), default_futures=True
    ),
    "holders_growth_7d": FieldDef(
        "holders_growth_7d", "holders_growth_7d", "percent", ("futures",), default_futures=True, format_kind="percent"
    ),
    "price_momentum_score": FieldDef(
        "price_momentum_score", "price_momentum_score", "number", ("futures",), default_futures=True
    ),
    "volatility_score": FieldDef(
        "volatility_score", "volatility_score", "number", ("futures",), default_futures=True
    ),
    "volume_7d_cv_score": FieldDef(
        "volume_7d_cv_score", "volume_7d_cv_score", "number", ("futures",), default_futures=True
    ),
    "listing_age_score": FieldDef(
        "listing_age_score", "listing_age_score", "number", ("futures",), default_futures=True
    ),
    "scored_at": FieldDef(
        "scored_at", "scored_at", "timestamp", ("futures",), default_futures=True, format_kind="timestamp"
    ),
    "spot_pair": FieldDef(
        "spot_pair",
        "spot_pair",
        "text",
        ("spot_universe",),
        default_spot_universe=True,
        filter_ops=TEXT_OPS,
    ),
    "spot_source_kind": FieldDef(
        "spot_source_kind",
        "spot_source_kind",
        "enum",
        ("spot_universe",),
        default_spot_universe=True,
        enum_key="spot_source_kind",
        filter_ops=ENUM_OPS,
    ),
    "market_cap_rank": FieldDef(
        "market_cap_rank",
        "market_cap_rank",
        "number",
        ("spot_universe",),
        default_spot_universe=True,
    ),
    "candidate_status": FieldDef(
        "candidate_status",
        "candidate_status",
        "enum",
        ("spot_universe",),
        default_spot_universe=True,
        enum_key="candidate_status",
        filter_ops=ENUM_OPS,
    ),
    "is_spot_only": FieldDef(
        "is_spot_only",
        "is_spot_only",
        "bool",
        ("spot_universe",),
        default_spot_universe=True,
        enum_key="is_spot_only",
        filter_ops=BOOL_OPS,
    ),
    "skip_reason": FieldDef(
        "skip_reason",
        "skip_reason",
        "text",
        ("spot_universe",),
        filter_ops=TEXT_OPS,
    ),
    "listing_time": FieldDef(
        "listing_time",
        "listing_time",
        "timestamp",
        ("spot_universe",),
        format_kind="timestamp",
        filter_ops=TIMESTAMP_OPS,
    ),
    "last_collected_at": FieldDef(
        "last_collected_at",
        "last_collected_at",
        "timestamp",
        ("spot_universe",),
        default_spot_universe=True,
        format_kind="timestamp",
        filter_ops=TIMESTAMP_OPS,
    ),
}


def fields_for_table(
    table: Literal["overview", "board", "futures", "spot_universe"], *, include_fdv: bool = False
) -> list[FieldDef]:
    result: list[FieldDef] = []
    for field in FIELD_REGISTRY.values():
        if table == "overview" and not field.in_overview:
            continue
        if table == "board" and not field.in_board:
            continue
        if table == "futures" and not field.in_futures:
            continue
        if table == "spot_universe" and not field.in_spot_universe:
            continue
        if field.key == "fdv" and not include_fdv:
            continue
        result.append(field)
    return result


def default_columns(
    table: Literal["overview", "board", "futures", "spot_universe"], *, include_fdv: bool = False
) -> list[str]:
    cols: list[str] = []
    for field in fields_for_table(table, include_fdv=include_fdv):
        if table == "overview" and field.default_overview:
            cols.append(field.key)
        elif table == "board" and field.default_board:
            cols.append(field.key)
        elif table == "futures" and field.default_futures:
            cols.append(field.key)
        elif table == "spot_universe" and field.default_spot_universe:
            cols.append(field.key)
    return cols


def enum_fields_for(columns: list[str]) -> list[str]:
    return [c for c in columns if c in FIELD_REGISTRY and FIELD_REGISTRY[c].enum_key]

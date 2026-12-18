from __future__ import annotations

import yaml
from pathlib import Path
from typing import Any

import pandas as pd

from dashboard.field_registry import FIELD_REGISTRY
from db.timezone import format_display_ts

ROOT = Path(__file__).resolve().parent.parent
LABELS_PATH = ROOT / "labels.yaml"


def load_labels(labels_path: Path | None = None) -> dict[str, Any]:
    path = labels_path or LABELS_PATH
    if not path.exists():
        return {"columns": {}, "enums": {}}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _trim_decimals(value: float, max_decimals: int = 2) -> str:
    text = f"{value:.{max_decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def format_compact_usd(value: Any, prefix: str = "$") -> str:
    """Format USD like Binance: $6.97M, $159.01M, $302.11K."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return "—"
    if amount != amount:  # NaN
        return "—"

    sign = "-" if amount < 0 else ""
    v = abs(amount)

    if v >= 1_000_000_000:
        return f"{sign}{prefix}{_trim_decimals(v / 1_000_000_000)}B"
    if v >= 1_000_000:
        return f"{sign}{prefix}{_trim_decimals(v / 1_000_000)}M"
    if v >= 1_000:
        return f"{sign}{prefix}{_trim_decimals(v / 1_000)}K"
    if v >= 1:
        return f"{sign}{prefix}{_trim_decimals(v)}"
    return f"{sign}{prefix}{_trim_decimals(v, max_decimals=4)}"


def format_significant(value: Any, digits: int = 5) -> str:
    """Format a number with fixed significant digits (default 5)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "—"
    if num != num:
        return "—"
    if num == 0:
        return "0"
    return f"{num:.{digits}g}"


COMPACT_USD_COLUMNS = ("market_cap", "fdv", "liquidity", "volume_24h", "futures_open_interest")
TIMESTAMP_COLUMNS = ("captured_at", "event_time", "scored_at", "last_collected_at", "created_at", "updated_at", "added_at")
FUNDING_RATE_COLUMNS = ("funding_rate", "last_funding_rate")


def _timestamp_columns_for(df: pd.DataFrame) -> tuple[str, ...]:
    cols: list[str] = []
    for col in df.columns:
        field = FIELD_REGISTRY.get(col)
        if field and field.field_type == "timestamp":
            cols.append(col)
            continue
        if col in TIMESTAMP_COLUMNS:
            cols.append(col)
    return tuple(dict.fromkeys(cols))


def _funding_rate_columns_for(df: pd.DataFrame) -> tuple[str, ...]:
    cols: list[str] = []
    for col in df.columns:
        field = FIELD_REGISTRY.get(col)
        if field and field.format_kind == "funding_rate_percent":
            cols.append(col)
            continue
        if col in FUNDING_RATE_COLUMNS:
            cols.append(col)
    return tuple(dict.fromkeys(cols))


def apply_funding_rate_columns(df: pd.DataFrame, columns: tuple[str, ...] | None = None) -> pd.DataFrame:
    """Convert stored decimal funding rate (0.0001) to display percent (0.01)."""
    if df.empty:
        return df
    out = df.copy()
    for col in columns or FUNDING_RATE_COLUMNS:
        if col in out.columns:
            out[col] = out[col].map(
                lambda v: None if v is None or (isinstance(v, float) and pd.isna(v)) else float(v) * 100.0
            )
    return out


def apply_timestamp_columns(df: pd.DataFrame, columns: tuple[str, ...] | None = None) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    target_cols = columns or TIMESTAMP_COLUMNS
    for col in target_cols:
        if col not in out.columns:
            continue
        field = FIELD_REGISTRY.get(col)
        if columns is None and field and field.field_type != "timestamp":
            continue
        out[col] = out[col].map(lambda value: format_display_ts(value))
    return out


def apply_compact_usd_columns(df: pd.DataFrame, columns: tuple[str, ...] | None = None) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    for col in columns or COMPACT_USD_COLUMNS:
        if col in out.columns:
            out[col] = out[col].map(format_compact_usd)
    return out


def translate_dataframe(
    df: pd.DataFrame,
    labels: dict[str, Any] | None = None,
    enum_fields: list[str] | None = None,
) -> pd.DataFrame:
    if df.empty:
        return df

    cfg = labels or load_labels()
    columns_map = cfg.get("columns") or {}
    enums = cfg.get("enums") or {}

    out = df.copy()
    fields = enum_fields or list(enums.keys())
    for field in fields:
        if field not in out.columns:
            continue
        mapping = enums.get(field) or {}
        if mapping:
            out[field] = out[field].map(lambda v: mapping.get(v, mapping.get(str(v), v)))

    rename = {k: v for k, v in columns_map.items() if k in out.columns}
    return out.rename(columns=rename)

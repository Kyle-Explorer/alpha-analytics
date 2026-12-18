from __future__ import annotations

from typing import Any

import pandas as pd

from dashboard.labels_util import format_compact_usd
from dashboard.table_views import show_data_table


def format_funding_pct(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    return f"{float(value) * 100:.2f}%"


def resolve_funding_values(history: list, latest_snap: dict[str, Any] | None) -> dict[str, Any]:
    result = {
        "funding_rate": None,
        "last_funding_rate": None,
        "funding_interval_hours": None,
    }
    if not latest_snap or latest_snap.get("has_futures") != 1:
        return result
    snaps = [dict(s) for s in history] if history else ([latest_snap] if latest_snap else [])
    for snap in reversed(snaps):
        for key in result:
            if result[key] is None and snap.get(key) is not None:
                result[key] = snap[key]
    if result["funding_rate"] is None and result["last_funding_rate"] is not None:
        result["funding_rate"] = result["last_funding_rate"]
    if result["last_funding_rate"] is None and result["funding_rate"] is not None:
        result["last_funding_rate"] = result["funding_rate"]
    if result["funding_interval_hours"] is None:
        result["funding_interval_hours"] = 8
    return result


def show_table(df: pd.DataFrame, labels: dict, enum_fields: list[str] | None = None) -> None:
    show_data_table(df, labels, visible_columns=list(df.columns))


def format_usd(value) -> str:
    return format_compact_usd(value)


def pct_label(v: Any) -> str:
    if v is None:
        return "—"
    try:
        return f"{float(v) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"

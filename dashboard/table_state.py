from __future__ import annotations

import json
from copy import deepcopy
from typing import Any, Literal

import pandas as pd

from dashboard.field_registry import FIELD_REGISTRY, FieldDef

FilterLogic = Literal["and", "or"]
TableKind = Literal["overview", "board", "futures", "spot_universe"]

SYSTEM_FILTERS: dict[str, dict[str, Any]] = {
    "all": {"label": "全部代币", "conditions": []},
    "high_control": {
        "label": "高控盘",
        "conditions": [{"field": "top10_pct", "op": ">=", "value": None}],
    },
    "harvest": {"label": "收割期", "conditions": [{"field": "phase", "op": "=", "value": "harvest"}]},
    "distribution": {
        "label": "出货预警",
        "conditions": [{"field": "phase", "op": "=", "value": "distribution"}],
    },
    "watchlist": {"label": "Watchlist", "conditions": [{"field": "on_watchlist", "op": "=", "value": 1}]},
    "has_futures": {"label": "已上合约", "conditions": [{"field": "has_futures", "op": "=", "value": 1}]},
    "negative_funding": {
        "label": "负资金费率",
        "conditions": [{"field": "funding_rate", "op": "<", "value": 0}],
    },
    "extreme_negative_funding": {
        "label": "极端负资金费率",
        "conditions": [{"field": "funding_rate", "op": "<=", "value": -0.01}],
    },
    "funding_1h": {
        "label": "1h 资金费率",
        "conditions": [{"field": "funding_interval_hours", "op": "=", "value": 1}],
    },
}

SPOT_SYSTEM_FILTERS: dict[str, dict[str, Any]] = {
    **SYSTEM_FILTERS,
    "spot_only": {
        "label": "Spot-only",
        "conditions": [{"field": "is_spot_only", "op": "=", "value": 1}],
    },
    "spot_listing_2026": {
        "label": "2026新上现货",
        "conditions": [{"field": "spot_source_kind", "op": "=", "value": "spot_listing_2026"}],
    },
    "market_cap_top200": {
        "label": "市值Top200",
        "conditions": [{"field": "spot_source_kind", "op": "=", "value": "market_cap_top200"}],
    },
    "pre_listing": {
        "label": "公告提前检测",
        "conditions": [{"field": "spot_source_kind", "op": "=", "value": "pre_listing_announcement"}],
    },
    "ingested_spot_only": {
        "label": "Spot-only已入库",
        "conditions": [{"field": "candidate_status", "op": "=", "value": "ingested_spot_only"}],
    },
}


def empty_filter_state() -> dict[str, Any]:
    return {"logic": "and", "conditions": []}


def system_filter_state(
    key: str,
    *,
    top10_min: float,
    presets: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    catalog = presets or SYSTEM_FILTERS
    preset = deepcopy(catalog.get(key, catalog["all"]))
    conditions = []
    for cond in preset.get("conditions", []):
        item = dict(cond)
        if item.get("field") == "top10_pct" and item.get("value") is None:
            item["value"] = top10_min
        conditions.append(item)
    return {"logic": "and", "conditions": conditions}


def merge_filter_states(*states: dict[str, Any]) -> dict[str, Any]:
    conditions: list[dict[str, Any]] = []
    for state in states:
        conditions.extend(state.get("conditions") or [])
    return {"logic": "and", "conditions": conditions}


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and pd.isna(value):
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def _coerce_numeric(value: Any) -> float | None:
    if _is_empty(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _match_condition(row: pd.Series, condition: dict[str, Any]) -> bool:
    field = condition.get("field")
    op = condition.get("op")
    value = condition.get("value")
    if not field or field not in row.index:
        return True

    actual = row[field]
    field_def = FIELD_REGISTRY.get(field)
    if op == "is empty":
        return _is_empty(actual)
    if op == "is not empty":
        return not _is_empty(actual)

    if field_def and field_def.field_type in {"number", "percent", "percent_decimal"}:
        left = _coerce_numeric(actual)
        if op == "between":
            low = _coerce_numeric(condition.get("value_low"))
            high = _coerce_numeric(condition.get("value_high"))
            if left is None or low is None or high is None:
                return False
            return low <= left <= high
        right = _coerce_numeric(value)
        if left is None or right is None:
            return False
        if op == "=":
            return left == right
        if op == "!=":
            return left != right
        if op == ">":
            return left > right
        if op == ">=":
            return left >= right
        if op == "<":
            return left < right
        if op == "<=":
            return left <= right
        return True

    if field_def and field_def.field_type == "bool":
        left = int(actual) if not _is_empty(actual) else None
        right = int(value) if not _is_empty(value) else None
        if op == "=":
            return left == right
        if op == "!=":
            return left != right
        return True

    if field_def and field_def.field_type == "enum":
        left = str(actual) if not _is_empty(actual) else ""
        if op == "in":
            options = condition.get("values") or []
            return left in {str(v) for v in options}
        right = str(value) if not _is_empty(value) else ""
        if op == "=":
            return left == right
        if op == "!=":
            return left != right
        return True

    left = "" if _is_empty(actual) else str(actual)
    right = "" if _is_empty(value) else str(value)
    if op == "contains":
        return right.lower() in left.lower()
    if op == "=":
        return left == right
    if op == "!=":
        return left != right
    return True


def apply_table_filters(df: pd.DataFrame, filter_state: dict[str, Any] | None) -> pd.DataFrame:
    if df.empty or not filter_state:
        return df
    conditions = filter_state.get("conditions") or []
    if not conditions:
        return df
    logic = filter_state.get("logic", "and")
    mask = []
    for _, row in df.iterrows():
        results = [_match_condition(row, cond) for cond in conditions]
        if logic == "or":
            mask.append(any(results) if results else True)
        else:
            mask.append(all(results) if results else True)
    return df[pd.Series(mask, index=df.index)]


def load_saved_views(db, meta_key: str) -> list[dict[str, Any]]:
    with db.connect() as conn:
        raw = db.get_meta(conn, meta_key)
    if not raw:
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return payload.get("views") or []


def save_saved_views(db, meta_key: str, views: list[dict[str, Any]]) -> None:
    with db.connect() as conn:
        db.set_meta(conn, meta_key, json.dumps({"views": views}, ensure_ascii=False))


def next_view_name(views: list[dict[str, Any]]) -> str:
    used = {view.get("name") for view in views}
    index = 1
    while f"筛选视图{index}" in used:
        index += 1
    return f"筛选视图{index}"


def view_state(view: dict[str, Any]) -> dict[str, Any]:
    return {
        "columns": list(view.get("columns") or []),
        "system_filter": view.get("system_filter", "all"),
        "filter": deepcopy(view.get("filter") or empty_filter_state()),
    }


def states_equal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(b, sort_keys=True, ensure_ascii=False)

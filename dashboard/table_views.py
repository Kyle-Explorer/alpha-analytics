from __future__ import annotations

import html
from copy import deepcopy
from typing import Any, Literal

import pandas as pd
import streamlit as st

from dashboard.analysis_navigation import build_analysis_jump_url
from dashboard.field_registry import (
    FIELD_REGISTRY,
    default_columns,
    enum_fields_for,
    fields_for_table,
)
from dashboard.labels_util import (
    _funding_rate_columns_for,
    _timestamp_columns_for,
    apply_funding_rate_columns,
    apply_timestamp_columns,
    format_compact_usd,
    format_significant,
    load_labels,
    translate_dataframe,
)
from dashboard.table_state import (
    SYSTEM_FILTERS,
    SPOT_SYSTEM_FILTERS,
    apply_table_filters,
    empty_filter_state,
    load_saved_views,
    merge_filter_states,
    next_view_name,
    save_saved_views,
    states_equal,
    system_filter_state,
    view_state,
)
from dashboard.tier_editor import render_tier_batch_editor
from db.models import Database

TableKind = Literal["overview", "board", "futures", "spot_universe"]

ROW_ANALYSIS_TABLE_CSS = """
<style>
.aa-row-table-wrap {
    overflow-x: auto;
    width: 100%;
    margin: 0.25rem 0 1rem;
}
table.aa-row-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.875rem;
}
table.aa-row-table th.aa-action-col,
table.aa-row-table td.aa-action-col {
    border: none;
    background: transparent;
    padding: 0.35rem 0.45rem 0.35rem 0;
    text-align: center;
    vertical-align: middle;
    width: 3.75rem;
    white-space: nowrap;
}
table.aa-row-table th.aa-data-col,
table.aa-row-table td.aa-data-col {
    border: 1px solid #4a4a4a;
    padding: 0.35rem 0.55rem;
    text-align: left;
    vertical-align: middle;
}
table.aa-row-table thead th.aa-data-col {
    background: #2a2a2a;
    font-weight: 600;
    white-space: normal;
    line-height: 1.2;
    max-width: 5.5rem;
    cursor: pointer;
    user-select: none;
    vertical-align: bottom;
}
table.aa-row-table thead th.aa-data-col .aa-header-text {
    display: -webkit-box;
    -webkit-box-orient: vertical;
    -webkit-line-clamp: 2;
    overflow: hidden;
    line-height: 1.2;
    max-width: 5.5rem;
}
table.aa-row-table thead th.aa-data-col.aa-sort-asc::after {
    content: " ▲";
    font-size: 0.65rem;
    opacity: 0.75;
}
table.aa-row-table thead th.aa-data-col.aa-sort-desc::after {
    content: " ▼";
    font-size: 0.65rem;
    opacity: 0.75;
}
table.aa-row-table tbody tr:nth-child(even) td.aa-data-col {
    background: rgba(255, 255, 255, 0.03);
}
table.aa-row-table a.aa-analysis-link {
    display: inline-block;
    padding: 0.12rem 0.5rem;
    border-radius: 0.35rem;
    border: 1px solid #666666;
    text-decoration: none;
    color: inherit;
    font-size: 0.8rem;
    line-height: 1.2;
}
table.aa-row-table a.aa-analysis-link:hover {
    background: rgba(255, 255, 255, 0.08);
}
</style>
"""

ROW_ANALYSIS_TABLE_JS = """
<script>
(function () {
    function initRowAnalysisTables(root) {
        const scope = root || document;
        scope.querySelectorAll("table.aa-row-table").forEach(function (table) {
            if (table.dataset.aaSortBound === "1") {
                return;
            }
            table.dataset.aaSortBound = "1";
            const headers = table.querySelectorAll("thead th.aa-data-col");
            headers.forEach(function (th, colIndex) {
                th.addEventListener("click", function () {
                    const tbody = table.querySelector("tbody");
                    if (!tbody) {
                        return;
                    }
                    const rows = Array.from(tbody.querySelectorAll("tr"));
                    const current = th.dataset.sortDir === "asc" ? "asc" : th.dataset.sortDir === "desc" ? "desc" : null;
                    const next = current === "asc" ? "desc" : "asc";
                    headers.forEach(function (other) {
                        other.dataset.sortDir = "";
                        other.classList.remove("aa-sort-asc", "aa-sort-desc");
                    });
                    th.dataset.sortDir = next;
                    th.classList.add(next === "asc" ? "aa-sort-asc" : "aa-sort-desc");
                    const cellIndex = colIndex + 1;
                    rows.sort(function (a, b) {
                        const aCell = a.children[cellIndex];
                        const bCell = b.children[cellIndex];
                        const aVal = aCell ? (aCell.dataset.sortValue || aCell.textContent || "") : "";
                        const bVal = bCell ? (bCell.dataset.sortValue || bCell.textContent || "") : "";
                        const aNum = parseFloat(aVal);
                        const bNum = parseFloat(bVal);
                        if (!Number.isNaN(aNum) && !Number.isNaN(bNum) && aVal !== "" && bVal !== "") {
                            return next === "asc" ? aNum - bNum : bNum - aNum;
                        }
                        const cmp = String(aVal).localeCompare(String(bVal), undefined, { numeric: true, sensitivity: "base" });
                        return next === "asc" ? cmp : -cmp;
                    });
                    rows.forEach(function (row) {
                        tbody.appendChild(row);
                    });
                });
            });
        });
    }
    initRowAnalysisTables(document);
    const observer = new MutationObserver(function (mutations) {
        mutations.forEach(function (mutation) {
            mutation.addedNodes.forEach(function (node) {
                if (node.nodeType !== 1) {
                    return;
                }
                if (node.matches && node.matches("table.aa-row-table")) {
                    initRowAnalysisTables(node.parentElement || document);
                } else if (node.querySelectorAll) {
                    initRowAnalysisTables(node);
                }
            });
        });
    });
    observer.observe(document.body, { childList: true, subtree: true });
})();
</script>
"""


def _token_id_from_row(row: pd.Series) -> int | None:
    for key in ("token_id", "id"):
        if key not in row.index:
            continue
        val = row[key]
        if val is None or (isinstance(val, float) and pd.isna(val)):
            continue
        return int(val)
    return None


def _escape_html(text: str) -> str:
    return html.escape(text, quote=True)


def _is_empty_cell(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and pd.isna(value):
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def _cell_display_and_sort(
    field_key: str,
    raw_value: Any,
    display_value: Any,
) -> tuple[str, str]:
    if _is_empty_cell(raw_value) and _is_empty_cell(display_value):
        return "—", ""

    field_def = FIELD_REGISTRY.get(field_key)
    format_kind = field_def.format_kind if field_def else "default"
    field_type = field_def.field_type if field_def else "text"

    if format_kind == "sig5":
        try:
            num = float(raw_value)
        except (TypeError, ValueError):
            return "—", ""
        return format_significant(num), str(num)

    if format_kind == "compact_usd":
        try:
            amount = float(raw_value)
        except (TypeError, ValueError):
            return "—", ""
        return format_compact_usd(amount), str(amount)

    if format_kind == "funding_rate_percent":
        try:
            pct = float(display_value)
        except (TypeError, ValueError):
            return "—", ""
        return f"{pct:.2f}", str(pct)

    if format_kind == "percent":
        try:
            num = float(raw_value)
        except (TypeError, ValueError):
            return str(display_value), str(display_value).lower()
        return f"{num:.2f}", str(num)

    if format_kind == "percent_decimal":
        try:
            num = float(raw_value)
        except (TypeError, ValueError):
            return str(display_value), str(display_value).lower()
        return f"{num:.4f}", str(num)

    if format_kind == "funding_interval":
        try:
            hours = int(float(raw_value))
        except (TypeError, ValueError):
            return "—", ""
        return f"{hours} h", str(hours)

    if format_kind == "timestamp" or field_type == "timestamp":
        disp = str(display_value) if not _is_empty_cell(display_value) else "—"
        sort = "" if _is_empty_cell(raw_value) else str(raw_value)
        return disp, sort

    if field_type == "bool":
        disp = str(display_value) if not _is_empty_cell(display_value) else str(raw_value)
        truthy = raw_value in (1, True, "1", 1.0)
        return disp, "1" if truthy else "0"

    if field_type in {"number", "percent", "percent_decimal"}:
        disp = str(display_value) if not _is_empty_cell(display_value) else str(raw_value)
        try:
            return disp, str(float(raw_value))
        except (TypeError, ValueError):
            return disp, disp.lower()

    disp = str(display_value) if not _is_empty_cell(display_value) else str(raw_value)
    return disp, disp.lower()


def build_row_analysis_table_html(
    lookup_df: pd.DataFrame,
    subset: pd.DataFrame,
    display_df: pd.DataFrame,
    final_df: pd.DataFrame,
    cols: list[str],
    labels: dict[str, Any],
) -> str:
    columns_map = labels.get("columns") or {}
    header_labels = [columns_map.get(field_key, field_key) for field_key in cols]

    parts = [
        '<div class="aa-row-table-wrap"><table class="aa-row-table"><thead><tr>',
        '<th class="aa-action-col"></th>',
    ]
    parts.extend(
        f'<th class="aa-data-col" data-col="{idx}"><span class="aa-header-text">{_escape_html(label)}</span></th>'
        for idx, label in enumerate(header_labels)
    )
    parts.append("</tr></thead><tbody>")

    for row_idx in range(len(subset)):
        lookup_row = lookup_df.iloc[row_idx]
        token_id = _token_id_from_row(lookup_row)
        symbol = lookup_row.get("symbol")
        parts.append("<tr><td class=\"aa-action-col\">")
        if (
            token_id is not None
            and symbol is not None
            and not (isinstance(symbol, float) and pd.isna(symbol))
        ):
            href = build_analysis_jump_url(token_id, str(symbol))
            parts.append(
                f'<a class="aa-analysis-link" href="{_escape_html(href)}">分析</a>'
            )
        else:
            parts.append("—")
        parts.append("</td>")

        for field_key, header_label in zip(cols, header_labels):
            raw_value = subset.iloc[row_idx][field_key]
            display_value = (
                display_df.iloc[row_idx][field_key]
                if field_key in display_df.columns
                else raw_value
            )
            translated_value = (
                final_df.iloc[row_idx][header_label]
                if header_label in final_df.columns
                else display_value
            )
            disp, sort_val = _cell_display_and_sort(field_key, raw_value, translated_value)
            sort_attr = f' data-sort-value="{_escape_html(sort_val)}"' if sort_val else ""
            parts.append(
                f'<td class="aa-data-col"{sort_attr}>{_escape_html(disp)}</td>'
            )
        parts.append("</tr>")

    parts.append("</tbody></table></div>")
    return "".join(parts)


def build_row_analysis_table_document(
    lookup_df: pd.DataFrame,
    subset: pd.DataFrame,
    display_df: pd.DataFrame,
    final_df: pd.DataFrame,
    cols: list[str],
    labels: dict[str, Any],
) -> str:
    return (
        ROW_ANALYSIS_TABLE_CSS
        + build_row_analysis_table_html(lookup_df, subset, display_df, final_df, cols, labels)
        + ROW_ANALYSIS_TABLE_JS
    )


def render_row_analysis_table(
    lookup_df: pd.DataFrame,
    subset: pd.DataFrame,
    display_df: pd.DataFrame,
    final_df: pd.DataFrame,
    cols: list[str],
    labels: dict[str, Any],
) -> None:
    st.html(
        build_row_analysis_table_document(
            lookup_df, subset, display_df, final_df, cols, labels
        ),
        unsafe_allow_javascript=True,
    )


def _field_label(field_key: str, labels: dict[str, Any]) -> str:
    return (labels.get("columns") or {}).get(field_key, field_key)


def _build_column_config(display_df: pd.DataFrame, labels: dict[str, Any]) -> dict[str, Any]:
    columns_map = labels.get("columns") or {}
    config: dict[str, Any] = {}
    for field_key, field_def in FIELD_REGISTRY.items():
        if field_key not in display_df.columns:
            continue
        label = columns_map.get(field_key, field_key)
        if field_def.format_kind == "compact_usd":
            config[label] = st.column_config.NumberColumn(label, format="compact")
        elif field_def.format_kind == "sig5":
            config[label] = st.column_config.NumberColumn(label, format="%.5g")
        elif field_def.format_kind == "percent_decimal":
            config[label] = st.column_config.NumberColumn(label, format="%.4f")
        elif field_def.format_kind == "funding_rate_percent":
            config[label] = st.column_config.NumberColumn(label, format="%.2f")
        elif field_def.format_kind == "percent":
            config[label] = st.column_config.NumberColumn(label, format="%.2f")
        elif field_def.format_kind == "funding_interval":
            config[label] = st.column_config.NumberColumn(label, format="%d h")
    return config


def show_data_table(
    df: pd.DataFrame,
    labels: dict[str, Any],
    *,
    visible_columns: list[str],
    db: Database | None = None,
    session_prefix: str | None = None,
    enable_analysis_jump: bool = False,
) -> None:
    if df.empty:
        st.info("暂无数据。")
        return
    lookup_df = df.reset_index(drop=True)
    cols = [c for c in visible_columns if c in lookup_df.columns]
    subset = lookup_df[cols]
    display = apply_funding_rate_columns(subset, columns=_funding_rate_columns_for(subset))
    display = apply_timestamp_columns(display, columns=_timestamp_columns_for(display))
    enum_fields = enum_fields_for(cols)
    final_df = translate_dataframe(display, labels, enum_fields)
    column_config = _build_column_config(subset, labels)

    if enable_analysis_jump:
        render_row_analysis_table(
            lookup_df,
            subset,
            display,
            final_df,
            cols,
            labels,
        )
        return

    st.dataframe(
        final_df,
        use_container_width=True,
        hide_index=True,
        column_config=column_config,
    )


def _render_condition_editor(
    *,
    table_kind: TableKind,
    state_key: str,
    labels: dict[str, Any],
    top10_min: float,
) -> dict[str, Any]:
    if state_key not in st.session_state:
        st.session_state[state_key] = empty_filter_state()
    filter_state = st.session_state[state_key]
    available_fields = [f.key for f in fields_for_table(table_kind)]

    st.caption("表格筛选（多条件）")
    logic = st.selectbox(
        "条件关系",
        options=["and", "or"],
        index=0 if filter_state.get("logic", "and") == "and" else 1,
        key=f"{state_key}_logic",
    )
    conditions: list[dict[str, Any]] = []
    count = st.number_input(
        "条件数量",
        min_value=0,
        max_value=8,
        value=len(filter_state.get("conditions") or []),
        step=1,
        key=f"{state_key}_count",
    )

    for idx in range(int(count)):
        existing = (filter_state.get("conditions") or [{}])[idx] if idx < len(filter_state.get("conditions") or []) else {}
        c1, c2, c3 = st.columns([2, 1.2, 2])
        field = c1.selectbox(
            "字段",
            options=available_fields,
            index=available_fields.index(existing.get("field"))
            if existing.get("field") in available_fields
            else 0,
            format_func=lambda k: _field_label(k, labels),
            key=f"{state_key}_field_{idx}",
        )
        field_def = FIELD_REGISTRY[field]
        op = c2.selectbox(
            "操作",
            options=list(field_def.filter_ops),
            index=list(field_def.filter_ops).index(existing.get("op"))
            if existing.get("op") in field_def.filter_ops
            else 0,
            key=f"{state_key}_op_{idx}",
        )
        if op == "between":
            low_default = existing.get("value_low", "")
            high_default = existing.get("value_high", "")
            v1, v2 = c3.columns(2)
            value_low = v1.text_input("下限", value=str(low_default), key=f"{state_key}_low_{idx}")
            value_high = v2.text_input("上限", value=str(high_default), key=f"{state_key}_high_{idx}")
            conditions.append(
                {"field": field, "op": op, "value_low": value_low, "value_high": value_high}
            )
        elif op in {"is empty", "is not empty"}:
            conditions.append({"field": field, "op": op})
        elif field_def.field_type == "bool":
            default_index = 1 if existing.get("value") == 0 else 0
            value = c3.selectbox(
                "值",
                options=[1, 0],
                index=default_index,
                format_func=lambda v: "是" if v == 1 else "否",
                key=f"{state_key}_val_{idx}",
            )
            conditions.append({"field": field, "op": op, "value": value})
        elif field_def.field_type == "enum" and op == "in":
            enum_map = (labels.get("enums") or {}).get(field_def.enum_key or field, {})
            options = list(enum_map.keys())
            selected = c3.multiselect(
                "值",
                options=options,
                default=existing.get("values") or [],
                format_func=lambda v: enum_map.get(v, v),
                key=f"{state_key}_vals_{idx}",
            )
            conditions.append({"field": field, "op": op, "values": selected})
        else:
            default_val = existing.get("value", "")
            if field == "top10_pct" and default_val == "":
                default_val = top10_min
            value = c3.text_input("值", value=str(default_val), key=f"{state_key}_val_{idx}")
            conditions.append({"field": field, "op": op, "value": value})

    result = {"logic": logic, "conditions": conditions}
    st.session_state[state_key] = result
    return result


def _sync_filter_editor_widgets(state_key: str, filter_state: dict[str, Any]) -> None:
    """Keep Streamlit widget state in sync with the persisted filter state.

    The editor widgets each have their own keys. If those keys are left stale,
    Streamlit will ignore new default values and overwrite a loaded saved view
    with whatever was previously in the widgets.
    """
    conditions = filter_state.get("conditions") or []
    st.session_state[f"{state_key}_logic"] = filter_state.get("logic", "and")
    st.session_state[f"{state_key}_count"] = len(conditions)

    for idx in range(8):
        for suffix in ("field", "op", "val", "vals", "low", "high"):
            st.session_state.pop(f"{state_key}_{suffix}_{idx}", None)

    for idx, condition in enumerate(conditions[:8]):
        field = condition.get("field")
        field_def = FIELD_REGISTRY.get(field)
        if not field_def:
            continue
        op = condition.get("op")
        st.session_state[f"{state_key}_field_{idx}"] = field
        st.session_state[f"{state_key}_op_{idx}"] = op if op in field_def.filter_ops else field_def.filter_ops[0]
        if op == "between":
            st.session_state[f"{state_key}_low_{idx}"] = str(condition.get("value_low", ""))
            st.session_state[f"{state_key}_high_{idx}"] = str(condition.get("value_high", ""))
        elif op in {"is empty", "is not empty"}:
            continue
        elif field_def.field_type == "enum" and op == "in":
            st.session_state[f"{state_key}_vals_{idx}"] = condition.get("values") or []
        else:
            st.session_state[f"{state_key}_val_{idx}"] = condition.get("value", "")


def render_interactive_table(
    db: Database,
    df: pd.DataFrame,
    labels: dict[str, Any],
    *,
    table_kind: TableKind,
    meta_key: str,
    title: str,
    top10_min: float,
    show_fdv: bool,
    session_prefix: str,
    enable_tier_edit: bool = False,
    tier_labels: dict[Any, str] | None = None,
    system_filters: dict[str, dict[str, Any]] | None = None,
) -> None:
    if df.empty:
        st.subheader(f"{title}（0）")
        st.info("暂无数据。")
        return

    active_system_filters = system_filters or SYSTEM_FILTERS
    views = load_saved_views(db, meta_key)
    view_names = ["全部代币 / 不使用自定义视图"] + [v.get("name", "未命名") for v in views]
    available_field_keys = [f.key for f in fields_for_table(table_kind, include_fdv=show_fdv)]
    default_cols = default_columns(table_kind, include_fdv=show_fdv)
    columns_key = f"{session_prefix}_columns"
    system_filter_key = f"{session_prefix}_system_filter"
    custom_filter_key = f"{session_prefix}_custom_filter"
    saved_view_key = f"{session_prefix}_saved_view"
    applied_view_key = f"{session_prefix}_applied_saved_view"

    def _valid_columns(columns: list[str] | None) -> list[str]:
        return [c for c in (columns or default_cols) if c in available_field_keys] or default_cols

    def _clear_filters() -> None:
        empty = empty_filter_state()
        st.session_state[saved_view_key] = 0
        st.session_state[applied_view_key] = 0
        st.session_state[system_filter_key] = "all"
        st.session_state[custom_filter_key] = deepcopy(empty)
        _sync_filter_editor_widgets(custom_filter_key, empty)

    def _load_saved_view(index: int) -> None:
        if index <= 0:
            _clear_filters()
            return
        loaded = load_saved_views(db, meta_key)
        if index - 1 >= len(loaded):
            _clear_filters()
            return
        active = loaded[index - 1]
        loaded_filter = deepcopy(active.get("filter") or empty_filter_state())
        st.session_state[columns_key] = _valid_columns(active.get("columns"))
        st.session_state[system_filter_key] = active.get("system_filter", "all")
        st.session_state[custom_filter_key] = loaded_filter
        st.session_state[applied_view_key] = index
        _sync_filter_editor_widgets(custom_filter_key, loaded_filter)

    def _apply_saved_view() -> None:
        idx = st.session_state.get(saved_view_key, 0)
        _load_saved_view(idx)

    def _on_system_filter_change() -> None:
        st.session_state[saved_view_key] = 0
        st.session_state[applied_view_key] = 0
        if st.session_state.get(system_filter_key) == "all":
            empty = empty_filter_state()
            st.session_state[custom_filter_key] = deepcopy(empty)
            _sync_filter_editor_widgets(custom_filter_key, empty)

    if columns_key not in st.session_state:
        st.session_state[columns_key] = default_cols
    else:
        st.session_state[columns_key] = _valid_columns(st.session_state[columns_key])

    preselected_view_idx = st.session_state.get(saved_view_key, 0)
    if preselected_view_idx >= len(view_names):
        _clear_filters()
    elif preselected_view_idx > 0 and st.session_state.get(applied_view_key) != preselected_view_idx:
        _load_saved_view(preselected_view_idx)

    cols = st.columns(2)
    selected_view_idx = cols[0].selectbox(
        "自定义筛选视图",
        options=list(range(len(view_names))),
        format_func=lambda i: view_names[i],
        key=saved_view_key,
        on_change=_apply_saved_view,
    )
    system_key = cols[1].selectbox(
        "系统快捷筛选",
        options=list(active_system_filters.keys()),
        format_func=lambda k: active_system_filters[k]["label"]
        + (f" (≥{top10_min}%)" if k == "high_control" else ""),
        key=system_filter_key,
        on_change=_on_system_filter_change,
    )

    visible_columns = st.multiselect(
        "显示字段",
        options=available_field_keys,
        format_func=lambda k: _field_label(k, labels),
        key=columns_key,
    )

    with st.expander("表格内筛选", expanded=False):
        custom_filter = _render_condition_editor(
            table_kind=table_kind,
            state_key=custom_filter_key,
            labels=labels,
            top10_min=top10_min,
        )

    combined_filter = merge_filter_states(
        system_filter_state(system_key, top10_min=top10_min, presets=active_system_filters),
        custom_filter,
    )
    filtered = apply_table_filters(df, combined_filter)
    st.subheader(f"{title}（{len(filtered)}）")

    current_state = {
        "columns": visible_columns,
        "system_filter": system_key,
        "filter": custom_filter,
    }
    saved_state = view_state(views[selected_view_idx - 1]) if selected_view_idx > 0 else None
    if saved_state is None or not states_equal(current_state, saved_state):
        if st.button("保存为筛选视图", key=f"{session_prefix}_save_view"):
            views.append({"name": next_view_name(views), **current_state})
            save_saved_views(db, meta_key, views)
            st.success("已保存筛选视图")
            st.rerun()

    if selected_view_idx > 0:
        rename_col1, rename_col2 = st.columns([3, 1])
        new_name = rename_col1.text_input(
            "重命名当前视图",
            value=views[selected_view_idx - 1].get("name", ""),
            key=f"{session_prefix}_rename",
        )
        if rename_col2.button("保存名称", key=f"{session_prefix}_rename_save"):
            views[selected_view_idx - 1]["name"] = new_name.strip() or views[selected_view_idx - 1]["name"]
            save_saved_views(db, meta_key, views)
            st.rerun()
        if st.button("删除当前视图", key=f"{session_prefix}_delete_view"):
            views.pop(selected_view_idx - 1)
            save_saved_views(db, meta_key, views)
            st.rerun()

    show_data_table(
        filtered,
        labels,
        visible_columns=visible_columns,
        db=db,
        session_prefix=session_prefix,
        enable_analysis_jump=True,
    )

    if enable_tier_edit and tier_labels is not None:
        render_tier_batch_editor(
            db,
            filtered,
            tier_labels=tier_labels,
            session_prefix=session_prefix,
        )

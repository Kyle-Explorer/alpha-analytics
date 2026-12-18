from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from dashboard.chart_timeframes import (
    DEFAULT_CHART_TIMEFRAME,
    prepare_chart_dataframe,
)
from dashboard.labels_util import format_compact_usd

HOVER_TIME = "%{x|%Y-%m-%d %H:%M}"

PANEL_PRICE = "price"
PANEL_TOP10 = "top10"
PANEL_HOLDERS = "holders"
PANEL_COHORT = "cohort"
PANEL_FUNDING = "funding"
PANEL_OPEN_INTEREST = "open_interest"
PANEL_POSITION_RATIO = "position_ratio"
PANEL_FUNDING_INTERVAL = "funding_interval"
PANEL_VOLUME = "volume"

PANEL_LABELS = {
    PANEL_PRICE: "价格",
    PANEL_TOP10: "前十占比",
    PANEL_HOLDERS: "持币地址数",
    PANEL_COHORT: "持仓结构",
    PANEL_FUNDING: "合约费率",
    PANEL_OPEN_INTEREST: "未平仓合约总价值",
    PANEL_POSITION_RATIO: "持仓量多空比",
    PANEL_FUNDING_INTERVAL: "资费间隔",
    PANEL_VOLUME: "成交量",
}

COHORT_COLS = ("smart_money_pct", "kol_pct", "dev_pct", "pro_pct")
COHORT_SPECS = (
    ("smart_money_pct", "聪明钱占比", "#d97706"),
    ("kol_pct", "KOL占比", "#db2777"),
    ("dev_pct", "开发者占比", "#64748b"),
    ("pro_pct", "专业投资者占比", "#0d9488"),
)


def _hover_with_time(value_template: str) -> str:
    return f"{HOVER_TIME}<br>{value_template}<extra></extra>"


def _compact_usd_customdata(values: pd.Series) -> list[str]:
    return [format_compact_usd(value) for value in values]


_HOVER_PRICE = _hover_with_time("%{y:,.4g} USD")


def _trace_color(trace: go.Scatter | go.Bar) -> str | None:
    line = getattr(trace, "line", None)
    if line is not None and getattr(line, "color", None):
        return line.color
    marker = getattr(trace, "marker", None)
    if marker is not None:
        color = getattr(marker, "color", None)
        if isinstance(color, str):
            return color
    return None


def _style_trace_hover_labels(fig: go.Figure) -> None:
    for trace in fig.data:
        color = _trace_color(trace)
        if not color:
            continue
        trace.hoverlabel = dict(bgcolor=color, font_color="white", bordercolor=color)


def _padded_y_range(values: pd.Series, *, pad_ratio: float = 0.1, floor: float | None = None, ceil: float | None = None) -> list[float]:
    series = values.dropna()
    if series.empty:
        return [0, 1]
    vmin, vmax = float(series.min()), float(series.max())
    if vmin == vmax:
        delta = abs(vmin) * 0.05 or 1.0
        vmin -= delta
        vmax += delta
    else:
        pad = (vmax - vmin) * pad_ratio
        vmin -= pad
        vmax += pad
    if floor is not None:
        vmin = max(floor, vmin)
    if ceil is not None:
        vmax = min(ceil, vmax)
    if vmin >= vmax:
        vmax = vmin + 1
    return [vmin, vmax]


def _filter_history_by_range(df: pd.DataFrame, time_range: str) -> pd.DataFrame:
    return prepare_chart_dataframe(df, time_range)


def _bottom_shared_xaxis(fig: go.Figure) -> str:
    """Return the bottom subplot x-axis id (e.g. x5) for cross-subplot spikes."""
    max_idx = 1
    for key in fig.layout:
        if key == "xaxis":
            max_idx = max(max_idx, 1)
        elif key.startswith("xaxis") and key[5:].isdigit():
            max_idx = max(max_idx, int(key[5:]))
    return "x" if max_idx == 1 else f"x{max_idx}"


def _apply_hover_spikes(fig: go.Figure) -> None:
    """Cross-subplot grey dashed spike line and synced hover mode."""
    fig.update_layout(
        hovermode="x",
        hoversubplots="axis",
        hoverdistance=-1,
        spikedistance=-1,
    )
    fig.update_xaxes(
        showspikes=True,
        spikemode="across",
        spikesnap="cursor",
        spikecolor="#9ca3af",
        spikethickness=1,
        spikedash="dash",
        hoverformat="%Y-%m-%d %H:%M",
    )
    _style_trace_hover_labels(fig)


def _bind_traces_to_bottom_xaxis(fig: go.Figure) -> None:
    """Bind traces to bottom x-axis for manual multi-row layout (build_chart only)."""
    shared_x = _bottom_shared_xaxis(fig)
    fig.update_traces(xaxis=shared_x, selector=dict(type="scatter"))
    fig.update_traces(xaxis=shared_x, selector=dict(type="bar"))


def _apply_synced_hover(fig: go.Figure) -> None:
    """Alpha chart: unify traces on bottom x + hover spikes (single logical x-axis)."""
    _bind_traces_to_bottom_xaxis(fig)
    _apply_hover_spikes(fig)


def _yaxis_layout_name(row: int) -> str:
    return "yaxis" if row == 1 else f"yaxis{row}"


def _latest_y(series: pd.Series):
    valid = series.dropna()
    if valid.empty:
        return None
    return float(valid.iloc[-1])


def _connected_xy(df: pd.DataFrame, y: pd.Series | str) -> tuple[pd.Series, pd.Series]:
    """Drop missing y so the line joins last known → next known (same as pre-backfill)."""
    series = df[y] if isinstance(y, str) else y
    mask = series.notna()
    return df.loc[mask, "captured_at"], series.loc[mask]


def _paper_y_for_value(fig: go.Figure, *, row: int, y: float, y_range: list[float]) -> float:
    axis = fig.layout[_yaxis_layout_name(row)]
    domain = axis.domain or [0, 1]
    ymin, ymax = y_range
    if ymin >= ymax:
        return (domain[0] + domain[1]) / 2
    ratio = (float(y) - ymin) / (ymax - ymin)
    ratio = max(0.0, min(1.0, ratio))
    return domain[0] + ratio * (domain[1] - domain[0])


def _add_right_edge_value_text(
    fig: go.Figure,
    *,
    y,
    y_range: list[float],
    text: str,
    row: int,
    color: str = "#111827",
    xshift_index: int = 0,
) -> None:
    """Fixed latest value at plot right edge without referencing data axes."""
    if y is None or (isinstance(y, float) and pd.isna(y)) or not text:
        return
    fig.add_annotation(
        x=0.995,
        y=_paper_y_for_value(fig, row=row, y=float(y), y_range=y_range),
        xref="paper",
        yref="paper",
        text=text,
        showarrow=False,
        xanchor="right",
        xshift=-4 - xshift_index * 46,
        yanchor="middle",
        font=dict(color=color, size=11),
    )


def _yref(row: int) -> str:
    return "y" if row == 1 else f"y{row}"


def _row_domains(row_count: int, *, vertical_spacing: float = 0.05) -> dict[int, tuple[float, float]]:
    height = (1.0 - vertical_spacing * (row_count - 1)) / row_count
    domains: dict[int, tuple[float, float]] = {}
    for row in range(1, row_count + 1):
        top = 1.0 - (row - 1) * (height + vertical_spacing)
        bottom = top - height
        domains[row] = (max(0.0, bottom), min(1.0, top))
    return domains


def _range_with_refs(
    series: pd.Series,
    *refs: float,
    floor: float | None = None,
    ceil: float | None = None,
) -> list[float]:
    values = [series.dropna()]
    if refs:
        values.append(pd.Series(refs, dtype=float))
    return _padded_y_range(pd.concat(values, ignore_index=True), floor=floor, ceil=ceil)


def _add_manual_subplot_title(fig: go.Figure, *, text: str, domain: tuple[float, float]) -> None:
    # Sit inside the panel top so the label belongs to this row, not the gap
    # under the chart above (that gap used to show the next row's title).
    fig.add_annotation(
        text=text,
        xref="paper",
        yref="paper",
        x=0.5,
        y=domain[1] - 0.006,
        showarrow=False,
        xanchor="center",
        yanchor="top",
        font=dict(size=14),
    )


def _add_manual_hline(
    fig: go.Figure,
    *,
    row: int,
    y: float,
    text: str,
    color: str,
    dash: str,
) -> None:
    yref = _yref(row)
    fig.add_shape(
        type="line",
        xref="paper",
        yref=yref,
        x0=0,
        x1=1,
        y0=y,
        y1=y,
        line=dict(color=color, dash=dash, width=1),
    )
    fig.add_annotation(
        xref="paper",
        yref=yref,
        x=1,
        y=y,
        text=text,
        showarrow=False,
        xanchor="right",
        yanchor="bottom",
        font=dict(color=color, size=10),
    )


def _x_range(values: pd.Series) -> list:
    x_values = pd.to_datetime(values).dropna()
    if x_values.empty:
        return []
    xmin, xmax = x_values.min(), x_values.max()
    if xmin == xmax:
        xmin -= pd.Timedelta(minutes=1)
        xmax += pd.Timedelta(minutes=1)
    return [xmin, xmax]


def _series_has_data(df: pd.DataFrame, column: str) -> bool:
    return column in df.columns and df[column].notna().any()


def _normalize_visible_panels(visible_panels: set[str] | list[str] | tuple[str, ...] | None) -> set[str] | None:
    if visible_panels is None:
        return None
    return set(visible_panels)


def resolve_visible_panels(
    available: list[str],
    visible_panels: set[str] | list[str] | tuple[str, ...] | None,
) -> list[str]:
    wanted = _normalize_visible_panels(visible_panels)
    if wanted is None:
        return list(available)
    return [panel for panel in available if panel in wanted]


def available_alpha_panels(df: pd.DataFrame, *, has_futures: bool) -> list[str]:
    panels: list[str] = []
    if _series_has_data(df, "price"):
        panels.append(PANEL_PRICE)
    if _series_has_data(df, "top10_pct"):
        panels.append(PANEL_TOP10)
    if _series_has_data(df, "holders"):
        panels.append(PANEL_HOLDERS)
    if any(_series_has_data(df, col) for col in COHORT_COLS):
        panels.append(PANEL_COHORT)
    if has_futures and (
        _series_has_data(df, "funding_rate") or _series_has_data(df, "last_funding_rate")
    ):
        panels.append(PANEL_FUNDING)
    if has_futures and _series_has_data(df, "futures_open_interest"):
        panels.append(PANEL_OPEN_INTEREST)
    if has_futures and _series_has_data(df, "futures_ls_position_ratio"):
        panels.append(PANEL_POSITION_RATIO)
    if has_futures and _series_has_data(df, "funding_interval_hours"):
        panels.append(PANEL_FUNDING_INTERVAL)
    return panels


def available_spot_panels(
    df: pd.DataFrame,
    futures_df: pd.DataFrame,
    *,
    has_futures: bool,
) -> list[str]:
    panels: list[str] = []
    if _series_has_data(df, "price"):
        panels.append(PANEL_PRICE)
    if _series_has_data(df, "volume_24h"):
        panels.append(PANEL_VOLUME)
    if has_futures and not futures_df.empty and (
        _series_has_data(futures_df, "funding_rate") or _series_has_data(futures_df, "last_funding_rate")
    ):
        panels.append(PANEL_FUNDING)
    if has_futures and not futures_df.empty and _series_has_data(futures_df, "futures_open_interest"):
        panels.append(PANEL_OPEN_INTEREST)
    if has_futures and not futures_df.empty and _series_has_data(futures_df, "futures_ls_position_ratio"):
        panels.append(PANEL_POSITION_RATIO)
    return panels


def list_available_alpha_panels(
    history: list,
    *,
    time_range: str = DEFAULT_CHART_TIMEFRAME,
    has_futures: bool = False,
) -> list[str]:
    df = pd.DataFrame([dict(r) for r in history])
    if df.empty:
        return []
    df = _filter_history_by_range(df, time_range)
    if df.empty:
        return []
    for col in COHORT_COLS:
        if col not in df.columns:
            df[col] = pd.NA
    return available_alpha_panels(df, has_futures=has_futures)


def list_available_spot_panels(
    history: list,
    *,
    futures_history: list | None = None,
    time_range: str = DEFAULT_CHART_TIMEFRAME,
    has_futures: bool = False,
) -> list[str]:
    df = pd.DataFrame([dict(r) for r in history])
    if df.empty:
        return []
    df = _filter_history_by_range(df, time_range)
    if df.empty:
        return []
    futures_df = pd.DataFrame([dict(r) for r in (futures_history or [])])
    if not futures_df.empty:
        futures_df = _filter_history_by_range(futures_df, time_range)
    return available_spot_panels(df, futures_df, has_futures=has_futures)


def _empty_chart(title: str) -> go.Figure:
    fig = go.Figure()
    fig.update_layout(title=title)
    return fig


def build_chart(
    history: list,
    strategy: dict,
    *,
    time_range: str = DEFAULT_CHART_TIMEFRAME,
    has_futures: bool = False,
    summary: dict[str, str] | None = None,
    visible_panels: set[str] | list[str] | tuple[str, ...] | None = None,
) -> go.Figure:
    df = pd.DataFrame([dict(r) for r in history])
    if df.empty:
        return _empty_chart("暂无历史数据，请先运行采集器")

    df = _filter_history_by_range(df, time_range)
    if df.empty:
        return _empty_chart("所选时间范围内暂无数据")

    top10_min = strategy.get("top10_min_pct", 95.0)
    for col in COHORT_COLS:
        if col not in df.columns:
            df[col] = pd.NA

    panels = resolve_visible_panels(
        available_alpha_panels(df, has_futures=has_futures),
        visible_panels,
    )
    if not panels:
        return _empty_chart("未选择任何图表面板")

    row_of = {panel: index + 1 for index, panel in enumerate(panels)}
    row_count = len(panels)
    title_by_panel = {
        PANEL_PRICE: "价格 (USD)",
        PANEL_TOP10: "前十占比 (%)",
        PANEL_HOLDERS: "持币地址数",
        PANEL_COHORT: "持仓结构 (%)",
        PANEL_FUNDING: "合约费率 (%)",
        PANEL_OPEN_INTEREST: "未平仓合约总价值",
        PANEL_POSITION_RATIO: "持仓量多空比",
        PANEL_FUNDING_INTERVAL: "资费间隔 (小时)",
    }
    subplot_titles = {row_of[panel]: title_by_panel[panel] for panel in panels}

    fig = go.Figure()
    domains = _row_domains(row_count, vertical_spacing=0.06)
    y_ranges: dict[int, list[float]] = {}
    y_titles: dict[int, str] = {}
    y_axis_extras: dict[int, dict] = {}
    latest_labels: list[dict] = []

    if PANEL_PRICE in row_of:
        row = row_of[PANEL_PRICE]
        price_range = _padded_y_range(df["price"])
        y_ranges[row] = price_range
        y_titles[row] = "USD"
        px, py = _connected_xy(df, "price")
        fig.add_trace(
            go.Scatter(
                x=px,
                y=py,
                name="价格 (USD)",
                xaxis="x",
                yaxis=_yref(row),
                line=dict(color="#2563eb", width=2),
                connectgaps=True,
                hovertemplate=_HOVER_PRICE,
            )
        )
        y = _latest_y(df["price"])
        if y is not None:
            latest_labels.append({"y": y, "y_range": price_range, "text": f"{y:,.4g}", "row": row, "color": "#2563eb"})

    if PANEL_TOP10 in row_of:
        row = row_of[PANEL_TOP10]
        top10_range = _range_with_refs(df["top10_pct"], top10_min, 99, floor=0, ceil=100)
        y_ranges[row] = top10_range
        y_titles[row] = "%"
        tx, ty = _connected_xy(df, "top10_pct")
        fig.add_trace(
            go.Scatter(
                x=tx,
                y=ty,
                name="前十占比 (%)",
                xaxis="x",
                yaxis=_yref(row),
                line=dict(color="#dc2626", width=2),
                connectgaps=True,
                hovertemplate=_hover_with_time("%{y:.2f}%"),
            )
        )
        _add_manual_hline(fig, row=row, y=top10_min, color="#f97316", dash="dash", text=f"{top10_min}%")
        _add_manual_hline(fig, row=row, y=99, color="#991b1b", dash="dot", text="99%")
        y = _latest_y(df["top10_pct"])
        if y is not None:
            latest_labels.append({"y": y, "y_range": top10_range, "text": f"{y:.2f}%", "row": row, "color": "#dc2626"})

    if PANEL_HOLDERS in row_of:
        row = row_of[PANEL_HOLDERS]
        holders_range = _padded_y_range(df["holders"], floor=0)
        y_ranges[row] = holders_range
        y_titles[row] = "地址数"
        hx, hy = _connected_xy(df, "holders")
        fig.add_trace(
            go.Scatter(
                x=hx,
                y=hy,
                name="持币地址数",
                xaxis="x",
                yaxis=_yref(row),
                line=dict(color="#16a34a", width=2),
                connectgaps=True,
                hovertemplate=_hover_with_time("%{y:,}"),
            )
        )
        y = _latest_y(df["holders"])
        if y is not None:
            latest_labels.append({"y": y, "y_range": holders_range, "text": f"{int(y):,}", "row": row, "color": "#16a34a"})

    if PANEL_COHORT in row_of:
        row = row_of[PANEL_COHORT]
        cohort_series = [df[col] for col in COHORT_COLS if df[col].notna().any()]
        cohort_range = _padded_y_range(pd.concat(cohort_series, ignore_index=True), floor=0)
        y_ranges[row] = cohort_range
        y_titles[row] = "%"
        label_index = 0
        for col, name, color in COHORT_SPECS:
            if not df[col].notna().any():
                continue
            cx, cy = _connected_xy(df, col)
            fig.add_trace(
                go.Scatter(
                    x=cx,
                    y=cy,
                    name=name,
                    xaxis="x",
                    yaxis=_yref(row),
                    line=dict(color=color, width=2),
                    connectgaps=True,
                    hovertemplate=_hover_with_time("%{y:.4g}%"),
                )
            )
            y = _latest_y(df[col])
            if y is not None:
                latest_labels.append(
                    {
                        "y": y,
                        "y_range": cohort_range,
                        "text": f"{y:.2g}%",
                        "row": row,
                        "color": color,
                        "xshift_index": label_index,
                    }
                )
                label_index += 1

    if PANEL_FUNDING in row_of:
        row = row_of[PANEL_FUNDING]
        current_pct = df["funding_rate"] * 100.0 if "funding_rate" in df.columns else pd.Series(dtype=float)
        settled_pct = (
            df["last_funding_rate"] * 100.0 if "last_funding_rate" in df.columns else pd.Series(dtype=float)
        )
        funding_range = _padded_y_range(pd.concat([current_pct, settled_pct], ignore_index=True))
        y_ranges[row] = funding_range
        y_titles[row] = "%"
        funding_label_index = 0
        if current_pct.notna().any():
            cx, cy = _connected_xy(df, current_pct)
            fig.add_trace(
                go.Scatter(
                    x=cx,
                    y=cy,
                    name="当前预估费率",
                    xaxis="x",
                    yaxis=_yref(row),
                    line=dict(color="#7c3aed", width=2),
                    connectgaps=True,
                    hovertemplate=_hover_with_time("%{y:.4f}%"),
                )
            )
            y = _latest_y(current_pct)
            if y is not None:
                latest_labels.append(
                    {
                        "y": y,
                        "y_range": funding_range,
                        "text": f"{y:.2f}%",
                        "row": row,
                        "color": "#7c3aed",
                        "xshift_index": funding_label_index,
                    }
                )
                funding_label_index += 1
        if settled_pct.notna().any():
            sx, sy = _connected_xy(df, settled_pct)
            fig.add_trace(
                go.Scatter(
                    x=sx,
                    y=sy,
                    name="上次实收费率",
                    xaxis="x",
                    yaxis=_yref(row),
                    line=dict(color="#ea580c", width=2, dash="dash"),
                    connectgaps=True,
                    hovertemplate=_hover_with_time("%{y:.4f}%"),
                )
            )
            y = _latest_y(settled_pct)
            if y is not None:
                latest_labels.append(
                    {
                        "y": y,
                        "y_range": funding_range,
                        "text": f"{y:.2f}%",
                        "row": row,
                        "color": "#ea580c",
                        "xshift_index": funding_label_index,
                    }
                )

    if PANEL_OPEN_INTEREST in row_of:
        row = row_of[PANEL_OPEN_INTEREST]
        oi_range = _padded_y_range(df["futures_open_interest"], floor=0)
        y_ranges[row] = oi_range
        y_titles[row] = "USD"
        y_axis_extras[row] = dict(exponentformat="SI", showexponent="all")
        ox, oy = _connected_xy(df, "futures_open_interest")
        fig.add_trace(
            go.Scatter(
                x=ox,
                y=oy,
                name="未平仓合约总价值",
                xaxis="x",
                yaxis=_yref(row),
                line=dict(color="#0f766e", width=2),
                connectgaps=True,
                customdata=_compact_usd_customdata(oy),
                hovertemplate=_hover_with_time("%{customdata}"),
            )
        )
        y = _latest_y(df["futures_open_interest"])
        if y is not None:
            latest_labels.append(
                {
                    "y": y,
                    "y_range": oi_range,
                    "text": format_compact_usd(y),
                    "row": row,
                    "color": "#0f766e",
                }
            )

    if PANEL_POSITION_RATIO in row_of:
        row = row_of[PANEL_POSITION_RATIO]
        position_range = _range_with_refs(df["futures_ls_position_ratio"], 1.0, floor=0)
        y_ranges[row] = position_range
        y_titles[row] = "Ratio"
        px, py = _connected_xy(df, "futures_ls_position_ratio")
        fig.add_trace(
            go.Scatter(
                x=px,
                y=py,
                name="持仓量多空比",
                xaxis="x",
                yaxis=_yref(row),
                line=dict(color="#ea580c", width=2),
                connectgaps=True,
                hovertemplate=_hover_with_time("%{y:.3f}"),
            )
        )
        _add_manual_hline(fig, row=row, y=1.0, color="#64748b", dash="dash", text="1.0 中性")
        y = _latest_y(df["futures_ls_position_ratio"])
        if y is not None:
            latest_labels.append(
                {
                    "y": y,
                    "y_range": position_range,
                    "text": f"{y:.3f}",
                    "row": row,
                    "color": "#ea580c",
                }
            )

    if PANEL_FUNDING_INTERVAL in row_of:
        row = row_of[PANEL_FUNDING_INTERVAL]
        interval_range = _padded_y_range(df["funding_interval_hours"], floor=0)
        y_ranges[row] = interval_range
        y_titles[row] = "小时"
        ix, iy = _connected_xy(df, "funding_interval_hours")
        fig.add_trace(
            go.Scatter(
                x=ix,
                y=iy,
                name="资费间隔",
                xaxis="x",
                yaxis=_yref(row),
                mode="lines+markers",
                line=dict(color="#0891b2", width=2, shape="hv"),
                marker=dict(size=5),
                connectgaps=True,
                hovertemplate=_hover_with_time("%{y:.0f} 小时"),
            )
        )
        y = _latest_y(df["funding_interval_hours"])
        if y is not None:
            latest_labels.append(
                {
                    "y": y,
                    "y_range": interval_range,
                    "text": f"{int(y)}h",
                    "row": row,
                    "color": "#0891b2",
                }
            )

    layout_axes = {
        "xaxis": dict(
            domain=[0, 1],
            anchor=_yref(row_count),
            title_text="时间 (UTC+8)",
            type="date",
            range=_x_range(df["captured_at"]),
        )
    }
    for row in range(1, row_count + 1):
        layout_axes[_yaxis_layout_name(row)] = dict(
            domain=list(domains[row]),
            anchor="x",
            title_text=y_titles.get(row, ""),
            range=y_ranges.get(row, [0, 1]),
            **y_axis_extras.get(row, {}),
        )
        _add_manual_subplot_title(fig, text=subplot_titles[row], domain=domains[row])

    chart_height = 220 * row_count + (110 if summary else 60)
    fig.update_layout(
        height=chart_height,
        showlegend=PANEL_COHORT in row_of or PANEL_FUNDING in row_of,
        legend=dict(orientation="h", yanchor="bottom", y=1.01, x=0),
        margin=dict(t=110 if summary else 60, b=40),
        **layout_axes,
    )
    _apply_synced_hover(fig)
    for label in latest_labels:
        _add_right_edge_value_text(fig, **label)

    if summary:
        summary_text = "  |  ".join(f"{key}: {value}" for key, value in summary.items() if value and value != "—")
        if summary_text:
            fig.add_annotation(
                text=summary_text,
                xref="paper",
                yref="paper",
                x=0,
                y=1.08,
                showarrow=False,
                xanchor="left",
                align="left",
                font=dict(size=12, color="#111827"),
            )
    return fig



def build_spot_only_chart(
    history: list,
    *,
    futures_history: list | None = None,
    has_futures: bool = False,
    time_range: str = DEFAULT_CHART_TIMEFRAME,
    summary: dict[str, str] | None = None,
    visible_panels: set[str] | list[str] | tuple[str, ...] | None = None,
) -> go.Figure:
    df = pd.DataFrame([dict(r) for r in history])
    if df.empty:
        return _empty_chart("暂无现货 K 线数据，请先运行采集器")

    df = _filter_history_by_range(df, time_range)
    if df.empty:
        return _empty_chart("所选时间范围内暂无数据")

    futures_df = pd.DataFrame([dict(r) for r in (futures_history or [])])
    if not futures_df.empty:
        futures_df = _filter_history_by_range(futures_df, time_range)

    panels = resolve_visible_panels(
        available_spot_panels(df, futures_df, has_futures=has_futures),
        visible_panels,
    )
    if not panels:
        return _empty_chart("未选择任何图表面板")

    title_by_panel = {
        PANEL_PRICE: "Binance Spot 价格 (USD)",
        PANEL_VOLUME: "成交量",
        PANEL_FUNDING: "资金费率 (%)",
        PANEL_OPEN_INTEREST: "未平仓合约总价值",
        PANEL_POSITION_RATIO: "持仓量多空比",
    }
    subplot_titles = [title_by_panel[panel] for panel in panels]
    row_of = {panel: index + 1 for index, panel in enumerate(panels)}
    row_count = len(panels)

    fig = make_subplots(
        rows=row_count,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        subplot_titles=subplot_titles,
    )

    if PANEL_PRICE in row_of:
        row = row_of[PANEL_PRICE]
        fig.add_trace(
            go.Scatter(
                x=df["captured_at"],
                y=df["price"],
                name="Spot 价格",
                line=dict(color="#2563eb", width=2),
                connectgaps=True,
                hovertemplate=_HOVER_PRICE,
            ),
            row=row,
            col=1,
        )
        fig.update_yaxes(title_text="USD", range=_padded_y_range(df["price"]), row=row, col=1)

    if PANEL_VOLUME in row_of:
        row = row_of[PANEL_VOLUME]
        fig.add_trace(
            go.Bar(
                x=df["captured_at"],
                y=df["volume_24h"],
                name="成交量",
                marker_color="#94a3b8",
                hovertemplate=_hover_with_time("%{y:,.4g}"),
            ),
            row=row,
            col=1,
        )
        fig.update_yaxes(title_text="Volume", row=row, col=1)

    if PANEL_FUNDING in row_of:
        row = row_of[PANEL_FUNDING]
        effective_rate = futures_df["funding_rate"].copy()
        if "last_funding_rate" in futures_df.columns:
            effective_rate = effective_rate.fillna(futures_df["last_funding_rate"])
        effective_rate = effective_rate * 100
        fx, fy = _connected_xy(futures_df, effective_rate)
        fig.add_trace(
            go.Scatter(
                x=fx,
                y=fy,
                name="资金费率",
                line=dict(color="#7c3aed", width=2),
                connectgaps=True,
                hovertemplate=_hover_with_time("%{y:.4f}%"),
            ),
            row=row,
            col=1,
        )
        fig.add_hline(y=0, line_dash="dash", line_color="#94a3b8", row=row, col=1)
        fig.update_yaxes(title_text="%", row=row, col=1)

    if PANEL_OPEN_INTEREST in row_of:
        row = row_of[PANEL_OPEN_INTEREST]
        ox, oy = _connected_xy(futures_df, "futures_open_interest")
        fig.add_trace(
            go.Scatter(
                x=ox,
                y=oy,
                name="未平仓合约总价值",
                line=dict(color="#0f766e", width=2),
                connectgaps=True,
                customdata=_compact_usd_customdata(oy),
                hovertemplate=_hover_with_time("%{customdata}"),
            ),
            row=row,
            col=1,
        )
        fig.update_yaxes(
            title_text="USD",
            range=_padded_y_range(futures_df["futures_open_interest"], floor=0),
            exponentformat="SI",
            showexponent="all",
            row=row,
            col=1,
        )

    if PANEL_POSITION_RATIO in row_of:
        row = row_of[PANEL_POSITION_RATIO]
        lx, ly = _connected_xy(futures_df, "futures_ls_position_ratio")
        fig.add_trace(
            go.Scatter(
                x=lx,
                y=ly,
                name="持仓量多空比",
                line=dict(color="#ea580c", width=2),
                connectgaps=True,
                hovertemplate=_hover_with_time("%{y:.3f}"),
            ),
            row=row,
            col=1,
        )
        fig.add_hline(
            y=1.0,
            line_dash="dash",
            line_color="#64748b",
            annotation_text="1.0 中性",
            row=row,
            col=1,
        )
        fig.update_yaxes(title_text="Ratio", row=row, col=1)

    chart_height = 280 * row_count + (80 if summary else 20)
    x_range = _x_range(df["captured_at"])
    fig.update_layout(
        height=chart_height,
        showlegend=False,
        margin=dict(t=110 if summary else 60, b=40),
    )
    fig.update_xaxes(
        title_text="时间 (UTC+8)",
        type="date",
        range=x_range if x_range else None,
        row=row_count,
        col=1,
    )
    for row in range(1, row_count):
        fig.update_xaxes(type="date", row=row, col=1)
    _apply_hover_spikes(fig)

    if summary:
        summary_text = "  |  ".join(f"{key}: {value}" for key, value in summary.items() if value and value != "—")
        if summary_text:
            fig.add_annotation(
                text=summary_text,
                xref="paper",
                yref="paper",
                x=0,
                y=1.08,
                showarrow=False,
                xanchor="left",
                align="left",
                font=dict(size=12, color="#111827"),
            )
    return fig


def has_onchain_snapshot(history: list) -> bool:
    for row in history:
        item = dict(row)
        if item.get("top10_pct") is not None or item.get("holders") is not None:
            return True
    return False


def latest_score_row(conn, token_id: int):
    return conn.execute(
        "SELECT * FROM harvest_scores WHERE token_id = ? ORDER BY scored_at DESC LIMIT 1",
        (token_id,),
    ).fetchone()

from __future__ import annotations

from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from db.repositories import ahr999 as ahr999_repo
from macro.ahr999 import (
    POINT_TYPE_HIGH,
    POINT_TYPE_LOW,
    daily_series_to_df,
    filter_turning_points,
    load_turning_points_csv,
    marker_style,
    summarize_turning_points,
    turning_points_from_db_rows,
)


def _format_date(value) -> str:
    if value is None or pd.isna(value):
        return "—"
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)[:10]


def _format_price(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    return f"{float(value):,.0f}"


def _load_turning_points_df(db) -> pd.DataFrame:
    with db.connect() as conn:
        rows = db.get_ahr999_turning_points(conn)
    if rows:
        return turning_points_from_db_rows(rows)
    try:
        return load_turning_points_csv()
    except FileNotFoundError:
        return pd.DataFrame()


def _load_daily_df(db) -> pd.DataFrame:
    with db.connect() as conn:
        rows = db.get_ahr999_daily_series(conn)
    return daily_series_to_df(rows)


def build_daily_ahr999_chart(
    daily_df: pd.DataFrame,
    turning_df: pd.DataFrame,
    *,
    thresholds: dict[str, float],
) -> go.Figure:
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    if daily_df.empty:
        fig.update_layout(height=520, title="暂无 AHR999 日线数据")
        return fig

    line_df = daily_df.sort_values("date")
    fig.add_trace(
        go.Scatter(
            x=line_df["date"],
            y=line_df["ahr999"],
            name="AHR999",
            mode="lines",
            line=dict(color="#6366f1", width=2),
            hovertemplate="%{x|%Y-%m-%d}<br>AHR999: %{y:.3f}<extra></extra>",
        ),
        secondary_y=False,
    )
    fig.add_trace(
        go.Scatter(
            x=line_df["date"],
            y=line_df["btc_close"],
            name="BTC 收盘",
            mode="lines",
            line=dict(color="#f59e0b", width=1.4),
            hovertemplate="%{x|%Y-%m-%d}<br>BTC: %{y:,.0f}<extra></extra>",
        ),
        secondary_y=True,
    )

    low_line = thresholds.get("extreme_low", 0.45)
    high_line = thresholds.get("high", 1.2)
    fig.add_hline(y=low_line, line_dash="dash", line_color="#16a34a", annotation_text=f"抄底 {low_line}")
    fig.add_hline(y=high_line, line_dash="dash", line_color="#dc2626", annotation_text=f"定投上沿 {high_line}")

    if not turning_df.empty:
        for point_type, subset in turning_df.groupby("point_type", sort=False):
            sample = subset.iloc[0]
            style = marker_style(sample)
            fig.add_trace(
                go.Scatter(
                    x=subset["date"],
                    y=subset["ahr999"],
                    name=str(point_type),
                    mode="markers",
                    marker=dict(
                        color=style["color"],
                        symbol=style["symbol"],
                        size=style["size"] + 4,
                        line=dict(width=1.2, color="#111827"),
                    ),
                    customdata=subset.apply(
                        lambda row: (
                            f"{'极端' if row.get('is_extreme') else ''}{row.get('point_type')}".strip()
                        ),
                        axis=1,
                    ),
                    hovertemplate="%{customdata}<br>%{x|%Y-%m-%d}<br>AHR999: %{y:.3f}<extra></extra>",
                ),
                secondary_y=False,
            )

    fig.update_layout(
        height=620,
        margin=dict(l=40, r=40, t=40, b=40),
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02),
        xaxis=dict(
            rangeselector=dict(
                buttons=[
                    dict(count=1, label="1Y", step="year", stepmode="backward"),
                    dict(count=2, label="2Y", step="year", stepmode="backward"),
                    dict(count=4, label="4Y", step="year", stepmode="backward"),
                    dict(step="all", label="全部"),
                ]
            ),
            rangeslider=dict(visible=True, thickness=0.08),
            type="date",
        ),
    )
    fig.update_yaxes(title_text="AHR999", type="log", secondary_y=False)
    fig.update_yaxes(title_text="BTC USD", type="log", secondary_y=True)
    return fig


def render_ahr999_cycle_tab(db, config: dict) -> None:
    st.subheader("AHR999 周期")
    cfg = config.get("ahr999") or {}
    tp_cfg = cfg.get("turning_points") or {}
    cal_cfg = cfg.get("calibration") or {}
    thresholds = {
        "extreme_low": float(tp_cfg.get("extreme_low_threshold", 0.45)),
        "high": float(tp_cfg.get("high_threshold", 1.2)),
    }

    daily_df = _load_daily_df(db)
    turning_df = _load_turning_points_df(db)
    summary = summarize_turning_points(turning_df) if not turning_df.empty else {}

    with db.connect() as conn:
        latest_daily = db.get_latest_ahr999_daily(conn)
        candidates = db.get_ahr999_candidates(conn)

    c1, c2, c3, c4, c5 = st.columns(5)
    if latest_daily:
        c1.metric(
            "当前 AHR999",
            f"{latest_daily.get('ahr999', 0):.3f}",
            _format_date(latest_daily.get("date")),
        )
        c2.metric("BTC 收盘", _format_price(latest_daily.get("btc_close")))
    if summary.get("latest_high"):
        lh = summary["latest_high"]
        c3.metric("最近确认高点", _format_date(lh.get("date")), f"AHR999 {lh.get('ahr999'):.2f}")
    if summary.get("latest_low"):
        ll = summary["latest_low"]
        c4.metric("最近确认低点", _format_date(ll.get("date")), f"AHR999 {ll.get('ahr999'):.2f}")
    c5.metric("待确认候选", len(candidates))

    if latest_daily and latest_daily.get("source") != "coinglass" and latest_daily.get("calibration_delta") is not None:
        delta = float(latest_daily["calibration_delta"])
        max_delta = float(cal_cfg.get("max_abs_delta", 0.03))
        cg = latest_daily.get("coinglass_ahr999")
        msg = f"CoinGlass={cg:.3f}，本地偏差 {delta:+.4f}" if cg is not None else f"校准偏差 {delta:+.4f}"
        if abs(delta) > max_delta:
            st.warning(f"校准偏差超过阈值（{max_delta}）：{msg}")
        else:
            st.caption(msg)

    if daily_df.empty:
        st.info(
            "暂无 CoinGlass AHR999 日线。运行 "
            "`python collector/ahr999_collector.py` "
            "从 CoinGlass 页面读取历史数据。"
        )
    else:
        st.caption(
            f"CoinGlass 日线 {_format_date(daily_df['date'].min())} → "
            f"{_format_date(daily_df['date'].max())}，共 {len(daily_df)} 天"
        )
        st.plotly_chart(
            build_daily_ahr999_chart(daily_df, turning_df, thresholds=thresholds),
            use_container_width=True,
        )

    if candidates:
        st.markdown("#### 候选拐点（待确认）")
        for cand in candidates:
            cid = int(cand["id"])
            reason = cand.get("reason") or {}
            with st.container(border=True):
                st.markdown(
                    f"**{cand['date']} · {cand['point_type']} · "
                    f"AHR999 {cand.get('ahr999', 0):.3f}**"
                )
                st.caption(
                    f"分数 {cand.get('score')} · BTC {_format_price(cand.get('btc_price'))} · "
                    f"原因 {reason.get('kind', '—')}"
                )
                note_key = f"ahr999_cand_note_{cid}"
                note = st.text_input("备注", key=note_key, value=cand.get("note") or "")
                c_ok, c_no = st.columns(2)
                if c_ok.button("确认入库", key=f"ahr999_confirm_{cid}"):
                    with db.connect() as conn:
                        db.confirm_ahr999_candidate(conn, cid, note=note)
                    st.rerun()
                if c_no.button("驳回", key=f"ahr999_reject_{cid}"):
                    with db.connect() as conn:
                        db.reject_ahr999_candidate(conn, cid, note=note)
                    st.rerun()

    st.markdown("#### 已确认拐点")
    f1, f2 = st.columns(2)
    type_filter = f1.selectbox(
        "类型筛选",
        options=["全部", POINT_TYPE_HIGH, POINT_TYPE_LOW],
        index=0,
        key="ahr999_tp_filter",
    )
    extreme_only = f2.checkbox("仅极端点", value=False, key="ahr999_extreme_only")

    if turning_df.empty:
        st.caption("暂无已确认拐点。")
        return

    filtered = filter_turning_points(
        turning_df,
        point_type=None if type_filter == "全部" else type_filter,
        extreme_only=extreme_only,
    )
    display = filtered.copy()
    display["date"] = display["date"].apply(_format_date)
    display["btc_price_date"] = display["btc_price_date"].apply(_format_date)
    display["related_btc_date"] = display["related_btc_date"].apply(_format_date)
    display["is_extreme"] = display["is_extreme"].map(lambda x: "是" if x else "否")
    display["btc_price"] = display["btc_price"].apply(_format_price)
    display["related_btc_price"] = display["related_btc_price"].apply(_format_price)
    display["ahr999"] = display["ahr999"].map(lambda x: f"{x:.2f}" if pd.notna(x) else "—")
    table_cols = {
        "date": "日期",
        "date_precision": "日期精度",
        "point_type": "类型",
        "is_extreme": "是否极端",
        "ahr999": "AHR999",
        "btc_price": "BTC价格",
        "btc_price_date": "BTC价格日期",
        "related_btc_price": "关联BTC高/低点",
        "related_btc_date": "关联BTC日期",
        "note": "备注",
    }
    for col in table_cols:
        if col not in display.columns:
            display[col] = "—"
    st.dataframe(
        display[list(table_cols.keys())].rename(columns=table_cols),
        use_container_width=True,
        hide_index=True,
    )

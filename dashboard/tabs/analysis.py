from __future__ import annotations

import pandas as pd
import streamlit as st

from collector.tier_manager import tier0_default_interval_minutes
from dashboard.chart_timeframes import (
    CHART_TIMEFRAMES,
    DEFAULT_CHART_TIMEFRAME,
    max_history_days,
    normalize_timeframe,
    spot_timeframe_caption,
    timeframe_caption,
)
from dashboard.charts import (
    PANEL_LABELS,
    build_chart,
    build_spot_only_chart,
    has_onchain_snapshot,
    latest_score_row,
    list_available_alpha_panels,
    list_available_spot_panels,
)
from dashboard.formatting import format_funding_pct, format_usd, resolve_funding_values, show_table
from dashboard.recovery import DashboardReads
from dashboard.tier_editor import render_single_token_tier_editor
from dashboard.tabs.notes_reminders import render_notes_and_reminders
from dashboard.token_labels import render_lifecycle_reason_card, token_source_label
from dashboard.token_picker import pick_token, save_pending_view
from db.dashboard_reads import dashboard_read

CHART_TIMEFRAME_OPTIONS = [k for k in CHART_TIMEFRAMES.keys()]


def render_analysis_tab(
    db,
    config,
    labels,
    *,
    show_fdv: bool,
    phase_labels: dict,
    tier_labels: dict,
    strategy: dict | None = None,
    reads: DashboardReads,
):
    def load_tokens():
        with dashboard_read(db) as conn:
            if reads.remote:
                return db.get_analysis_tokens(conn)
            return db.get_tokens(conn, include_offline=True)

    if reads.remote and not reads.offline:
        reads.refresh = st.button("刷新数据", key="analysis_refresh",
                                  help="重新读取币种和当前分析数据，跳过本次会话缓存。")
        if reads.refresh:
            reads.invalidate()
    tokens = reads.load("币种列表", load_tokens, ttl=60)
    if not tokens:
        st.warning("数据库中暂无代币，请先运行采集器。")
        st.stop()

    token = pick_token(
        db,
        tokens,
        scope_key="analysis",
        label="选择代币",
        track_views=not reads.offline,
        remember=not reads.offline,
        defer_writes=reads.remote,
    )
    if token is None:
        st.stop()

    chart_strategy = strategy if strategy is not None else config.get("strategy", {})

    token_id = int(token["id"])
    if (st.session_state.get("analysis_current_token_id") != token_id
            or st.session_state.get("analysis_time_range") not in CHART_TIMEFRAME_OPTIONS):
        st.session_state["analysis_current_token_id"] = token_id
        st.session_state["analysis_time_range"] = DEFAULT_CHART_TIMEFRAME

    # 384 half-hour bars take eight days. Reserve two more for alignment and
    # share the window across the fine scales. Keep large exports on libSQL.
    fine = st.session_state["analysis_time_range"] in {"1m", "5m", "15m", "30m"}
    chart_days = 10 if reads.remote and fine else None
    since_days = None if chart_days else max_history_days()

    def load_details():
        with (dashboard_read(db) if chart_days else db.connect()) as conn:
            history = db.get_snapshot_history(
                conn, token["id"], since_days=since_days, chart_days=chart_days, token=token
            )
            # Alpha history already includes its futures fields and latest row.
            # Only spot charts need a separate derivatives series.
            onchain = has_onchain_snapshot(history)
            spot = bool(token["is_spot_only"]) or (not onchain and (
                token["graduated_spot"] or token["source_type"] == "spot_universe"
            ))
            futures_history = db.get_futures_metric_history(
                conn, token["id"], since_days=since_days, chart_days=chart_days
            ) if spot else []
            latest_snap_row = (dict(history[-1]) if onchain and not spot
                               else db.get_latest_snapshot_for_token(conn, token["id"]))
            events = db.get_events_for_token(conn, token["id"])
            score = latest_score_row(conn, token["id"])
            token_row = token
            lifecycle_reason = db.get_lifecycle_reason(conn, int(token["id"]))
        return history, futures_history, latest_snap_row, events, score, token_row, lifecycle_reason

    history, futures_history, latest_snap_row, events, score, token_row, lifecycle_reason = reads.load(
        "单币详情", load_details, token_id=token_id, ttl=30, window_days=chart_days
    )
    if reads.offline and latest_snap_row:
        st.caption(f"快照时间 {latest_snap_row['captured_at']}")

    token_row_dict = dict(token_row) if token_row else dict(token)
    is_offline_alpha = (
        int(token_row_dict.get("offline") or 0) == 1
        and int(token_row_dict.get("is_manual") or 0) == 0
        and int(token_row_dict.get("graduated_spot") or 0) == 0
    )
    # Graduated Alpha→Spot keep Alpha chart/metrics (top10 etc.), like manual OPG/KAT.
    is_graduated = int(token_row_dict.get("graduated_spot") or 0) == 1
    is_spot_only = int(token_row_dict.get("is_spot_only") or 0) == 1

    latest_snap = latest_snap_row or (dict(history[-1]) if history else None)
    funding = resolve_funding_values(futures_history or history, latest_snap)
    has_futures = bool(latest_snap and latest_snap.get("has_futures") == 1)
    if latest_snap and latest_snap.get("futures_provenance"):
        st.caption("本轮部分合约指标由 Coinalyze 补充，账户多空比不代表大户持仓比。")
    if latest_snap and (latest_snap.get("has_futures") is None or
                        (has_futures and funding["funding_rate"] is None)):
        st.warning("合约状态或实时费率缺失，暂停展示本轮收割评分与做空风险。")
        score = None
    onchain_available = has_onchain_snapshot(history)
    # Prefer Alpha metric layout for graduated/manual even when a few fields are sparse.
    use_alpha_metrics = (
        is_graduated
        or int(token_row_dict.get("is_manual") or 0) == 1
        or (not is_spot_only and onchain_available)
    )

    if is_spot_only and is_graduated:
        spot_msg = (
            "该代币已从 Alpha 毕业；Dynamic Info 价格已失效或未更新，"
            "图表改用 Binance Spot K 线价格/成交量。"
        )
        if has_futures:
            spot_msg += " 若已采集合约数据，还会展示资金费率与大户持仓多空比。"
        else:
            spot_msg += " 暂无合约数据。"
        st.info(spot_msg)
    elif is_graduated and not onchain_available:
        spot_msg = (
            "该代币已毕业上现货；当前暂无 top10/持有人等 Dynamic Info 链上字段，"
            "图表先用 Binance Spot K 线展示价格/成交量，采集仍会尝试拉取 Alpha 指标。"
        )
        if has_futures:
            spot_msg += " 合约相关面板随快照一并展示。"
        st.info(spot_msg)
    elif is_spot_only or (
        token_row_dict.get("source_type") == "spot_universe"
        and not onchain_available
        and not is_graduated
    ):
        spot_msg = (
            "该代币来自现货采集池，暂无 Binance Dynamic Info 链上数据；"
            "图表展示 Binance Spot K 线价格/成交量。"
        )
        if has_futures:
            spot_msg += " 若已采集合约数据，还会展示资金费率与大户持仓多空比。"
        else:
            spot_msg += " 暂无合约数据。"
        st.info(spot_msg)

    if is_offline_alpha:
        st.warning(
            "该 Alpha 条目当前被 API 标记为 offline（列表状态），"
            "不等于永久下架或停止交易。"
            "0–1 级仍按原频率继续采集；已有历史快照的代币会继续探测，"
            "交易恢复后自动接着入库。图表展示历史快照。"
        )
    if lifecycle_reason:
        render_lifecycle_reason_card(lifecycle_reason)

    chart_summary: dict[str, str] = {}
    if score:
        chart_summary["阶段"] = phase_labels.get(score["phase"], score["phase"])
        chart_summary["收割评分"] = f"{score['harvest_score']:.1f}"
        chart_summary["做空风险"] = "禁止做空区" if score["short_risk"] else "—"
    if latest_snap:
        if latest_snap.get("top10_pct") is not None:
            chart_summary["top10"] = f"{latest_snap['top10_pct']:.2f}%"
        if latest_snap.get("market_cap") is not None:
            chart_summary["流通市值"] = format_usd(latest_snap["market_cap"])
    if has_futures:
        chart_summary["当前预估费率"] = format_funding_pct(funding["funding_rate"])
        chart_summary["上次实收费率"] = format_funding_pct(funding["last_funding_rate"])
        chart_summary["资费间隔"] = (
            f"{int(funding['funding_interval_hours'])}h"
            if funding["funding_interval_hours"] is not None
            else "—"
        )
        if latest_snap and latest_snap.get("futures_open_interest") is not None:
            chart_summary["未平仓合约总价值"] = format_usd(latest_snap["futures_open_interest"])
        if latest_snap and latest_snap.get("futures_ls_position_ratio") is not None:
            chart_summary["持仓量多空比"] = f"{float(latest_snap['futures_ls_position_ratio']):.3f}"

    with st.container(border=True):
        st.markdown(f"### {token['symbol']} 单币分析")
        st.caption(f"数据来源：{token_source_label(token_row_dict)}")

        if score:
            phase_label = phase_labels.get(score["phase"], score["phase"])
            c1, c2, c3, c4, c5 = st.columns(5)
            c1.metric("阶段", phase_label)
            c2.metric("收割评分", f"{score['harvest_score']:.1f}")
            c3.metric("做空风险", "禁止做空区" if score["short_risk"] else "—")
            c4.metric("采集等级", tier_labels.get(token["tier"], token["tier"]))
            if latest_snap and latest_snap.get("top10_pct") is not None:
                c5.metric("当前 top10", f"{latest_snap['top10_pct']:.2f}%")

        if latest_snap:
            if use_alpha_metrics:
                mc1, mc2, mc3 = st.columns(3)
                mc1.metric("流通市值", format_usd(latest_snap.get("market_cap")))
                mc2.metric(
                    "流通率",
                    f"{latest_snap['circulation_rate']:.2f}%"
                    if latest_snap.get("circulation_rate") is not None
                    else "—",
                )
                if show_fdv:
                    mc3.metric("完全稀释市值", format_usd(latest_snap.get("fdv")))
            else:
                if has_futures:
                    sc1, sc2, sc3, sc4 = st.columns(4)
                else:
                    sc1, sc2 = st.columns(2)
                    sc3 = sc4 = None
                price = latest_snap.get("price")
                sc1.metric("Spot 价格", f"{price:,.4g}" if price is not None else "—")
                vol = latest_snap.get("volume_24h")
                sc2.metric("成交量", format_usd(vol) if vol is not None else "—")
                if has_futures and sc3 is not None and sc4 is not None:
                    sc3.metric("资金费率", format_funding_pct(funding["funding_rate"]))
                    ls_ratio = latest_snap.get("futures_ls_position_ratio")
                    sc4.metric(
                        "大户持仓多空比",
                        f"{float(ls_ratio):.3f}" if ls_ratio is not None else "—",
                    )

        if has_futures:
            fc1, fc2, fc3, fc4, fc5 = st.columns(5)
            fc1.metric("当前预估费率", format_funding_pct(funding["funding_rate"]))
            fc2.metric("上次实收费率", format_funding_pct(funding["last_funding_rate"]))
            fc3.metric(
                "当前资费间隔",
                f"{int(funding['funding_interval_hours'])}h"
                if funding["funding_interval_hours"] is not None
                else "—",
            )
            oi = latest_snap.get("futures_open_interest") if latest_snap else None
            fc4.metric("未平仓合约总价值", format_usd(oi) if oi is not None else "—")
            ls_ratio = latest_snap.get("futures_ls_position_ratio") if latest_snap else None
            fc5.metric("持仓量多空比", f"{float(ls_ratio):.3f}" if ls_ratio is not None else "—")

        if not reads.offline:
            render_single_token_tier_editor(
                db,
                token_row,
                config=config,
                tier_labels=tier_labels,
                tier0_default_minutes=tier0_default_interval_minutes(config),
            )

        time_range = st.radio(
            "K线刻度",
            options=CHART_TIMEFRAME_OPTIONS,
            horizontal=True,
            key="analysis_time_range",
        )
        time_range = normalize_timeframe(time_range)
        use_spot_chart = is_spot_only or (
            is_graduated and not onchain_available
        ) or (
            not is_graduated
            and (
                token_row_dict.get("source_type") == "spot_universe"
                and not onchain_available
            )
        )
        caption = spot_timeframe_caption(time_range) if use_spot_chart else timeframe_caption(time_range)
        st.caption(caption)
        if use_spot_chart:
            available_panels = list_available_spot_panels(
                history,
                futures_history=futures_history,
                time_range=time_range,
                has_futures=has_futures,
            )
        else:
            available_panels = list_available_alpha_panels(
                history,
                time_range=time_range,
                has_futures=has_futures,
            )
        panel_state_key = f"analysis_visible_panels_{token_id}_{'spot' if use_spot_chart else 'alpha'}"
        if panel_state_key not in st.session_state:
            st.session_state[panel_state_key] = list(available_panels)
        else:
            previous = list(st.session_state[panel_state_key])
            pruned = [panel for panel in available_panels if panel in previous]
            if pruned != previous:
                st.session_state[panel_state_key] = pruned
        visible_panels = st.multiselect(
            "显示图表",
            options=available_panels,
            format_func=lambda panel: PANEL_LABELS.get(panel, panel),
            key=panel_state_key,
            help="取消勾选会整块去掉该指标（含坐标轴）。图例点击只会隐藏折线。",
        )
        if use_spot_chart:
            spot_summary = {}
            if latest_snap and latest_snap.get("price") is not None:
                spot_summary["Spot 价格"] = f"{latest_snap['price']:,.4g}"
            if token_row_dict.get("spot_pair"):
                spot_summary["交易对"] = token_row_dict["spot_pair"]
            if has_futures:
                spot_summary["资金费率"] = format_funding_pct(funding["funding_rate"])
                ls_ratio = latest_snap.get("futures_ls_position_ratio") if latest_snap else None
                if ls_ratio is not None:
                    spot_summary["大户多空比"] = f"{float(ls_ratio):.3f}"
            fig = build_spot_only_chart(
                history,
                futures_history=futures_history,
                has_futures=has_futures,
                time_range=time_range,
                summary=spot_summary,
                visible_panels=visible_panels,
            )
        else:
            fig = build_chart(
                history,
                chart_strategy,
                time_range=time_range,
                has_futures=has_futures,
                summary=chart_summary,
                visible_panels=visible_panels,
            )
        st.plotly_chart(
            fig,
            use_container_width=True,
            config={
                "displayModeBar": True,
                "toImageButtonOptions": {
                    "format": "png",
                    "filename": f"{token['symbol']}_analysis",
                    "height": fig.layout.height or 980,
                    "width": 1400,
                    "scale": 2,
                },
            },
        )
        st.caption("导出图片时会包含上方阶段/评分/费率摘要。如需整页截图，可直接截取本卡片区域。")

    if not reads.offline:
        if reads.remote:
            save_pending_view(db, "analysis")
        render_notes_and_reminders(db, config, token)

    if events:
        st.subheader("事件时间轴")
        event_df = pd.DataFrame([dict(e) for e in events])
        show_table(event_df[["event_time", "event_type", "title"]], labels, ["event_type"])

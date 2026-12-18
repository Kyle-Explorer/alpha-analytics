from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from dashboard.formatting import pct_label
from dashboard.table_views import render_interactive_table
from scorer.backtest_runner import load_backtest_summary


def render_fp_backtest_panel(config: dict[str, Any]) -> None:
    summary = load_backtest_summary(config=config).get("futures_probability")
    if not summary:
        st.caption("Futures Probability 回测：暂无记录。运行 `python scorer/futures_probability.py --backtest`。")
        return
    if summary.get("insufficient_samples"):
        st.warning(
            f"Futures Probability 回测样本不足（{summary.get('samples', 0)}/"
            f"{summary.get('min_samples', 5)}），结果仅供参考。"
        )
    else:
        st.caption("Futures Probability 最近回测（基于历史上线合约标签）")
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("样本数", summary.get("samples", "—"))
    c2.metric("Top10 命中率", pct_label(summary.get("top10_hit_rate")))
    c3.metric("Top20 命中率", pct_label(summary.get("top20_hit_rate")))
    c4.metric("Top50 命中率", pct_label(summary.get("top50_hit_rate")))
    c5.metric("高分段(≥80)命中", pct_label(summary.get("high_score_hit_rate")))
    ranking = summary.get("ranking_metrics") or {}
    r1, r2, r3 = st.columns(3)
    r1.metric("MRR", ranking.get("mrr", "—"))
    r2.metric("NDCG@20", ranking.get("ndcg_at_20", "—"))
    r3.metric("有效 label 数", summary.get("unique_label_samples", "—"))
    if summary.get("sample_cutoffs"):
        st.caption(
            "Cutoff 样本："
            + " · ".join(f"{k}={v}" for k, v in (summary.get("sample_cutoffs") or {}).items())
        )
    buckets = summary.get("calibration_buckets") or {}
    if buckets:
        bucket_df = pd.DataFrame(
            [
                {
                    "分数桶": key,
                    "候选数": val.get("count"),
                    "命中数": val.get("hits"),
                    "命中率": pct_label(val.get("hit_rate")),
                }
                for key, val in buckets.items()
            ]
        )
        with st.expander("分数桶校准", expanded=False):
            st.dataframe(bucket_df, use_container_width=True, hide_index=True)
    if summary.get("run_at"):
        st.caption(f"回测时间：{summary.get('run_at')}")


def render_futures_probability_tab(
    db,
    config,
    labels: dict,
    *,
    show_fdv: bool,
    tier_labels: dict,
) -> None:
    top10_min = config.get("strategy", {}).get("top10_min_pct", 95.0)
    prob_labels = (labels.get("enums") or {}).get("probability_level") or {}

    with db.connect() as conn:
        rows = db.get_latest_futures_probability_scores(conn)

    st.caption(
        "仅展示未上合约代币，按 7 天内上 Binance Futures 的候选优先级排序。"
        "分数为相对排序模型，不代表精确概率。"
    )
    render_fp_backtest_panel(config)

    if not rows:
        st.info("暂无 Futures Probability 评分。运行 `python scorer/futures_probability.py` 生成候选榜。")
        return

    df = pd.DataFrame(rows)
    render_interactive_table(
        db,
        df,
        labels,
        table_kind="futures",
        meta_key="table_views:futures_probability",
        title="Futures Probability 候选榜",
        top10_min=top10_min,
        show_fdv=show_fdv,
        session_prefix="futures_probability",
        enable_tier_edit=True,
        tier_labels=tier_labels,
    )

    symbols = [r["symbol"] for r in rows if r.get("symbol")]
    if not symbols:
        return

    with st.expander("单币评分解释（score_explain）", expanded=False):
        selected = st.selectbox("选择代币", options=symbols, key="fp_explain_symbol")
        row = next((r for r in rows if r.get("symbol") == selected), None)
        if not row:
            st.info("未找到该代币评分。")
            return

        level = row.get("probability_level")
        st.markdown(
            f"**{selected}** · 分数 **{row.get('probability_score', '—')}** · "
            f"等级 **{prob_labels.get(level, level or '—')}**"
        )

        explain = row.get("score_explain") or {}
        if not isinstance(explain, dict):
            st.warning("暂无评分解释数据。")
            return

        tier_titles = {
            "S": "S 级特征（核心加分）",
            "A": "A 级特征（质量修正）",
            "B": "B 级特征（小幅加减）",
            "Penalty": "降权项",
        }
        for tier_key, title in tier_titles.items():
            items = explain.get(tier_key) or []
            if items:
                st.markdown(f"**{title}**")
                for item in items:
                    st.write(f"- {item}")
            elif tier_key in explain:
                st.markdown(f"**{title}**")
                st.caption("无")

        details = row.get("details") or {}
        missing = details.get("missing") or []
        if missing:
            st.markdown("**缺失特征（权重已重分配）**")
            st.write(", ".join(missing))

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from dashboard.db_cache import cached_harvest_board, db_cache_revision, db_path_str
from dashboard.formatting import pct_label
from dashboard.table_views import render_interactive_table
from scorer.backtest_runner import load_backtest_summary
from scorer.harvest_backtest import META_HARVEST_BEST


def render_harvest_backtest_panel(db, config: dict[str, Any]) -> None:
    summary = load_backtest_summary(config=config).get("harvest_strategy")
    if not summary:
        st.caption("策略榜单回测：暂无记录。运行 `python scorer/harvest_backtest.py --backtest`。")
        return
    if summary.get("insufficient_samples"):
        st.warning(
            f"策略回测样本不足（cutoff {summary.get('cutoff_points', 0)} 点），结果仅供参考。"
        )
    else:
        st.caption("策略榜单最近回测")
    hb = summary.get("harvest_board") or {}
    dbd = summary.get("distribution_board") or {}
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("收割榜 Top20 命中", pct_label(hb.get("top20_hit_rate")))
    c2.metric("收割榜误报率", pct_label(hb.get("false_positive_rate")))
    c3.metric("出货榜 Top20 命中", pct_label(dbd.get("top20_hit_rate")))
    c4.metric("出货榜误报率", pct_label(dbd.get("false_positive_rate")))
    with db.connect() as conn:
        best = db.get_json_meta(conn, META_HARVEST_BEST)
    if best:
        best_strategy = best.get("strategy") or {}
        current = config.get("strategy") or {}
        diff_rows = []
        for key, best_value in best_strategy.items():
            if best_value is None:
                continue
            current_value = current.get(key)
            diff_rows.append(
                {
                    "参数": key,
                    "当前配置": current_value,
                    "最新 best": best_value,
                    "是否一致": "是" if current_value == best_value else "否",
                }
            )
        if diff_rows:
            with st.expander("Latest / Best 参数对比", expanded=False):
                st.caption(
                    f"Best metric={best.get('metric', '—')} · 搜索时间={best.get('run_at', '—')}"
                )
                st.dataframe(pd.DataFrame(diff_rows), use_container_width=True, hide_index=True)
    if summary.get("run_at"):
        st.caption(f"回测时间：{summary.get('run_at')}")


def render_board(
    db,
    config,
    labels,
    board_key: str,
    title: str,
    show_fdv: bool,
    tier_labels: dict,
) -> None:
    top10_min = config.get("strategy", {}).get("top10_min_pct", 95.0)
    rev = db_cache_revision(db)
    path = db_path_str(db)
    enriched = cached_harvest_board(
        rev, path, board_key, float(top10_min), remote=db.uses_turso
    )

    df = pd.DataFrame(enriched)
    render_interactive_table(
        db,
        df,
        labels,
        table_kind="board",
        meta_key=f"table_views:board:{board_key}",
        title=title,
        top10_min=top10_min,
        show_fdv=show_fdv,
        session_prefix=f"board_{board_key}",
        enable_tier_edit=True,
        tier_labels=tier_labels,
    )


def render_strategy_boards_tab(db, config, labels, *, show_fdv: bool, tier_labels: dict) -> None:
    render_harvest_backtest_panel(db, config)
    render_board(db, config, labels, "harvest", "收割期榜", show_fdv, tier_labels)
    render_board(db, config, labels, "distribution", "出货预警榜", show_fdv, tier_labels)
    render_board(db, config, labels, "new_control", "新控盘股", show_fdv, tier_labels)

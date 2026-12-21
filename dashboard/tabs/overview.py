from __future__ import annotations

import pandas as pd
import streamlit as st

from dashboard.db_cache import cached_overview_list, cached_token_counts, db_cache_revision, db_path_str
from dashboard.recovery import DashboardReads
from dashboard.table_views import render_interactive_table, show_data_table


def render_overview_tab(
    db,
    labels,
    *,
    reads: DashboardReads,
    top10_min: float,
    bootstrap: bool | None,
    show_fdv: bool,
    tier_labels: dict,
) -> None:
    def load_overview():
        db_rev = hash(reads.revision) if reads.revision is not None else db_cache_revision(db)
        db_path = db_path_str(db)
        remote = db.uses_turso
        overview_rows = cached_overview_list(db_rev, db_path, remote=remote)
        token_counts = cached_token_counts(db_rev, db_path, remote=remote)
        with db.connect() as conn:
            tier_counts = conn.execute(
                """
                SELECT tier, COUNT(*) c FROM tokens
                WHERE (offline=0 OR is_manual=1) AND is_stock=0 GROUP BY tier ORDER BY tier
                """
            ).fetchall()
        return overview_rows, token_counts, tier_counts

    overview_rows, token_counts, tier_counts = reads.load("数据概览", load_overview)
    high_control_count = sum(
        1 for r in overview_rows if r.get("top10_pct") is not None and r["top10_pct"] >= top10_min
    )
    harvest_count = sum(1 for r in overview_rows if r.get("phase") == "harvest")
    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("活跃跟踪", len(overview_rows))
    col2.metric("离开 Alpha", token_counts["offline"])
    col3.metric("历史总计", token_counts["non_stock"])
    col4.metric(f"高控盘 (≥{top10_min}%)", high_control_count)
    col5.metric("收割期", harvest_count)
    st.caption(
        f"采集模式: {'未知' if bootstrap is None else '全量' if bootstrap else '分级'}"
        + " | 离开 Alpha 原因见「Alpha 离开原因」标签 | 现货采集池见「现货采集池」标签"
    )

    if tier_counts and not bootstrap:
        st.caption(
            "等级分布: "
            + ", ".join(f"{tier_labels.get(r['tier'], r['tier'])}={r['c']}" for r in tier_counts)
        )

    if overview_rows:
        df = pd.DataFrame(overview_rows)
        if reads.offline:
            show_data_table(df, labels, visible_columns=[
                "symbol", "captured_at", "price", "market_cap", "top10_pct", "funding_rate",
                "futures_open_interest", "futures_ls_account_ratio", "futures_ls_position_ratio",
            ])
            return
        render_interactive_table(
            db,
            df,
            labels,
            table_kind="overview",
            meta_key="table_views:data_overview",
            title="代币列表",
            top10_min=top10_min,
            show_fdv=show_fdv,
            session_prefix="overview",
            enable_tier_edit=True,
            tier_labels=tier_labels,
        )
    else:
        st.info("暂无数据。运行 `bash run_collector.sh --once` 开始采集。")

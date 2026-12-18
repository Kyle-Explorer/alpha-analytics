from __future__ import annotations

import pandas as pd
import streamlit as st

from dashboard.db_cache import cached_overview_list, cached_token_counts
from dashboard.table_views import render_interactive_table


def render_overview_tab(
    db,
    labels,
    *,
    db_rev: int,
    db_path: str,
    top10_min: float,
    bootstrap: bool,
    show_fdv: bool,
    tier_labels: dict,
) -> None:
    col1, col2, col3, col4, col5 = st.columns(5)
    remote = db.uses_turso
    overview_rows = cached_overview_list(db_rev, db_path, remote=remote)
    token_counts = cached_token_counts(db_rev, db_path, remote=remote)
    high_control_count = sum(
        1 for r in overview_rows if r.get("top10_pct") is not None and r["top10_pct"] >= top10_min
    )
    harvest_count = sum(1 for r in overview_rows if r.get("phase") == "harvest")
    with db.connect() as conn:
        tier_counts = conn.execute(
            """
            SELECT tier, COUNT(*) c FROM tokens
            WHERE (offline=0 OR is_manual=1) AND is_stock=0 GROUP BY tier ORDER BY tier
            """
        ).fetchall()

    col1.metric("活跃跟踪", len(overview_rows))
    col2.metric("离开 Alpha", token_counts["offline"])
    col3.metric("历史总计", token_counts["non_stock"])
    col4.metric(f"高控盘 (≥{top10_min}%)", high_control_count)
    col5.metric("收割期", harvest_count)
    st.caption(
        f"采集模式: {'全量' if bootstrap else '分级'}"
        + " | 离开 Alpha 原因见「Alpha 离开原因」标签 | 现货采集池见「现货采集池」标签"
    )

    if tier_counts and not bootstrap:
        st.caption(
            "等级分布: "
            + ", ".join(f"{tier_labels.get(r['tier'], r['tier'])}={r['c']}" for r in tier_counts)
        )

    if overview_rows:
        df = pd.DataFrame(overview_rows)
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

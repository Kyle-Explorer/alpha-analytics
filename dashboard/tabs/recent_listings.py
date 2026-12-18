from __future__ import annotations

from datetime import timedelta

import pandas as pd
import streamlit as st

from dashboard.db_cache import cached_recent_listings, db_cache_revision, db_path_str
from dashboard.labels_util import load_labels
from dashboard.table_views import show_data_table
from db.timezone import format_display_ts, now_datetime


def render_recent_listings_tab(db, tier_labels: dict) -> None:
    st.subheader("最近新上")
    st.caption("汇总 Alpha 新币、现货上线、合约上线；默认展示近 14 天，可切换窗口反复查看。")

    window_days = st.radio(
        "时间窗口",
        options=[7, 14, 30],
        format_func=lambda d: f"近 {d} 天",
        horizontal=True,
        key="recent_listings_window_days",
        index=1,
    )
    since = (now_datetime() - timedelta(days=int(window_days))).isoformat()

    rev = db_cache_revision(db)
    path = db_path_str(db)
    rows = cached_recent_listings(rev, path, since_iso=since, remote=db.uses_turso)

    if not rows:
        st.info(f"近 {window_days} 天内暂无新上记录。采集器同步后会自动出现。")
        return

    df = pd.DataFrame(rows)
    type_counts = df["listing_type"].value_counts().to_dict()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("合计", len(df))
    c2.metric("新 Alpha", type_counts.get("新 Alpha", 0))
    c3.metric("新上现货", type_counts.get("新上现货", 0))
    c4.metric("上合约", type_counts.get("上合约", 0))

    display = df.copy()
    display["listed_at"] = display["listed_at"].map(
        lambda v: format_display_ts(v) if v else "—"
    )
    display["tier_label"] = display["tier"].map(
        lambda t: tier_labels.get(int(t), t) if t is not None else "—"
    )
    display["观察期"] = display.apply(
        lambda r: "是" if r.get("listing_type") == "新 Alpha" and int(r.get("tier_locked") or 0) == 1 else "—",
        axis=1,
    )
    show_cols = [
        "symbol",
        "name",
        "listing_type",
        "listed_at",
        "tier_label",
        "观察期",
        "price",
        "market_cap",
    ]
    show_data_table(
        display,
        load_labels(),
        visible_columns=show_cols,
        db=db,
        session_prefix="recent_listings",
        enable_analysis_jump=True,
    )

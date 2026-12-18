from __future__ import annotations

import pandas as pd
import streamlit as st

from collector.spot_universe import is_usd_quoted_pair, spot_base_from_pair
from dashboard.db_cache import cached_spot_universe_overview, db_cache_revision, db_path_str
from dashboard.table_state import SPOT_SYSTEM_FILTERS
from dashboard.table_views import render_interactive_table


def _spot_anomaly_reason(symbol: str, spot_pair: str) -> str | None:
    sym = (symbol or "").upper()
    pair = (spot_pair or "").upper()
    if not pair:
        return "missing_spot_pair"
    if not is_usd_quoted_pair(pair):
        return "non_usd_quote"
    base = spot_base_from_pair(pair)
    if base != sym:
        return "base_symbol_mismatch"
    return None


def render_spot_universe_tab(
    db,
    config,
    labels,
    *,
    show_fdv: bool,
    tier_labels: dict,
) -> None:
    st.subheader("现货采集池")
    st.caption("包含市值 Top200、2026 新上现货、公告提前检测和每日新上币检测。")

    top10_min = config.get("strategy", {}).get("top10_min_pct", 95.0)
    rev = db_cache_revision(db)
    path = db_path_str(db)
    with db.connect() as conn:
        candidates = db.get_spot_universe_candidates(conn, limit=5000)
    overview_rows = cached_spot_universe_overview(
        rev, path, limit=5000, remote=db.uses_turso
    )

    if not candidates:
        st.info("暂无现货采集池候选。运行采集器后会自动同步。")
        return

    ingested_full = sum(1 for c in candidates if c.get("status") in {"ingested_full", "ingested"})
    ingested_spot_only = sum(1 for c in candidates if c.get("status") == "ingested_spot_only")
    linked = sum(1 for c in candidates if c.get("status") == "linked")
    pending = sum(1 for c in candidates if c.get("status") == "pending")
    skipped = sum(1 for c in candidates if c.get("status") == "skipped")
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("完整链上入库", ingested_full)
    c2.metric("Spot-only 入库", ingested_spot_only)
    c3.metric("已关联现有代币", linked)
    c4.metric("待补全/待验证", pending)
    c5.metric("已跳过/异常", skipped)

    anomaly_rows = []
    for row in overview_rows:
        reason = _spot_anomaly_reason(row.get("symbol"), row.get("spot_pair"))
        if reason:
            anomaly_rows.append(
                {
                    "symbol": row.get("symbol"),
                    "spot_pair": row.get("spot_pair"),
                    "tier": row.get("tier"),
                    "source_kind": row.get("spot_source_kind"),
                    "reason": reason,
                }
            )
    skipped_rows = [
        {
            "symbol": c.get("symbol"),
            "spot_pair": c.get("spot_pair"),
            "source_kind": c.get("source_kind"),
            "status": c.get("status"),
            "skip_reason": c.get("skip_reason"),
            "last_checked_at": c.get("last_checked_at"),
        }
        for c in candidates
        if c.get("status") == "skipped" or c.get("skip_reason")
    ]
    with st.expander("Skipped / Anomaly 视图", expanded=False):
        if anomaly_rows:
            st.markdown("**活跃现货池疑似异常**")
            st.dataframe(pd.DataFrame(anomaly_rows), use_container_width=True, hide_index=True)
        else:
            st.caption("活跃现货池未发现明显 pair/base 异常。")
        if skipped_rows:
            st.markdown("**已跳过候选**")
            st.dataframe(pd.DataFrame(skipped_rows), use_container_width=True, hide_index=True)
        else:
            st.caption("暂无 skipped 候选。")

    df = pd.DataFrame(overview_rows)
    render_interactive_table(
        db,
        df,
        labels,
        table_kind="spot_universe",
        meta_key="table_views:spot_universe",
        title="现货采集列表",
        top10_min=top10_min,
        show_fdv=show_fdv,
        session_prefix="spot_universe",
        enable_tier_edit=True,
        tier_labels=tier_labels,
        system_filters=SPOT_SYSTEM_FILTERS,
    )

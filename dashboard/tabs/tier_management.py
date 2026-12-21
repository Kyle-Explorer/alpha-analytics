from __future__ import annotations

import re

import pandas as pd
import streamlit as st

from collector.tier_manager import tier_assignment_standards, tier0_default_interval_minutes, token_collect_interval_minutes
from dashboard.recovery import DashboardReads
from dashboard.tier_editor import TIER_OPTIONS

_TIER_LABEL_RE = re.compile(r"^(\d+)级")


def merge_standards_with_tier_counts(
    standards: list[dict[str, str]],
    tier_counts: dict[int, int],
) -> list[dict[str, str]]:
    """Attach per-tier token counts to grading standards rows for display."""
    merged: list[dict[str, str]] = []
    for row in standards:
        out = dict(row)
        match = _TIER_LABEL_RE.match(out.get("等级", ""))
        if match:
            tier = int(match.group(1))
            out["当前数量"] = str(tier_counts.get(tier, 0))
        else:
            out["当前数量"] = "—"
        merged.append(out)
    return merged


def tier_select_index(current_tier: int) -> int:
    tier = int(current_tier) if current_tier is not None else 3
    if tier in TIER_OPTIONS:
        return TIER_OPTIONS.index(tier)
    return TIER_OPTIONS.index(3)


def render_tier_management_tab(db, config, tier_labels: dict):
    st.subheader("采集等级管理")

    with db.connect() as conn:
        tokens = db.get_tokens(conn)
        tier_count_rows = conn.execute(
            """
            SELECT tier, COUNT(*) c FROM tokens
            WHERE (offline=0 OR is_manual=1) AND is_stock=0
            GROUP BY tier ORDER BY tier
            """
        ).fetchall()
        last_assign = db.get_meta(conn, "last_tier_assignment_at")

    tier_counts = {int(r["tier"]): int(r["c"]) for r in tier_count_rows}
    standards = merge_standards_with_tier_counts(
        tier_assignment_standards(config),
        tier_counts,
    )
    st.markdown("#### 分级标准")
    st.dataframe(
        pd.DataFrame(standards),
        use_container_width=True,
        hide_index=True,
    )

    if last_assign:
        st.caption(f"上次自动分级: {last_assign}")

    if not tokens:
        st.info("暂无代币")
        st.stop()

    search = st.text_input("搜索代币", placeholder="输入 symbol...", key="tier_search")
    filter_tiers = st.multiselect(
        "筛选等级",
        TIER_OPTIONS,
        default=[0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
        format_func=lambda t: tier_labels.get(t, str(t)),
        key="tier_filter",
    )

    df = pd.DataFrame([dict(t) for t in tokens])
    if search:
        df = df[df["symbol"].str.contains(search.upper(), na=False)]
    if filter_tiers:
        df = df[df["tier"].isin(filter_tiers)]

    st.caption(f"显示 {len(df)} 个代币")
    tier0_default = tier0_default_interval_minutes(config)
    for _, row in df.iterrows():
        is_tier0 = int(row["tier"]) == 0
        col_widths = [2, 2, 1, 1, 2, 1] if is_tier0 else [2, 2, 2, 2, 1]
        cols = st.columns(col_widths)
        cols[0].write(f"**{row['symbol']}**")
        tier_label = tier_labels.get(row["tier"], row["tier"])
        if is_tier0:
            mins = token_collect_interval_minutes(row, config) or tier0_default
            cols[1].write(f"{tier_label} · 每 {int(mins)} 分钟")
        else:
            cols[1].write(tier_label)
        cols[2].write("手动" if row["is_manual"] else "Alpha")
        if is_tier0:
            cols[3].write("已锁定")
            new_interval = cols[4].number_input(
                "间隔(分)",
                min_value=1,
                max_value=1440,
                value=int(token_collect_interval_minutes(row, config) or tier0_default),
                step=1,
                key=f"tier0_interval_{row['id']}",
                label_visibility="collapsed",
            )
            save_col = cols[5]
        else:
            cols[3].write("已锁定" if row["tier_locked"] else "自动")
            new_interval = None
            save_col = cols[4]

        new_tier = save_col.selectbox(
            "调整",
            TIER_OPTIONS,
            index=tier_select_index(row["tier"]),
            format_func=lambda t: tier_labels.get(t, str(t)),
            key=f"tier_sel_{row['id']}",
            label_visibility="collapsed",
        )
        if save_col.button("保存", key=f"tier_save_{row['id']}"):
            with db.connect() as conn:
                if int(new_tier) == 0:
                    db.set_token_tier(
                        conn,
                        row["id"],
                        0,
                        locked=True,
                        collect_interval_minutes=int(new_interval or tier0_default),
                    )
                else:
                    db.set_token_tier(conn, row["id"], int(new_tier), locked=True)
            st.success(f"{row['symbol']} → {tier_labels.get(new_tier, new_tier)}")
            DashboardReads.invalidate()
            st.rerun()

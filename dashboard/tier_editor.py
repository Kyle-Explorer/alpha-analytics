from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from collector.tier_manager import DEFAULT_TIER0_INTERVAL_MINUTES, token_collect_interval_minutes
from dashboard.recovery import DashboardReads

TIER_OPTIONS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]


def _as_optional_int(value: Any, default: int | None = None) -> int | None:
    """Coerce editor cell values; treat None/NaN/blank as missing."""
    if value is None:
        return default
    try:
        if pd.isna(value):
            return default
    except (TypeError, ValueError):
        pass
    if isinstance(value, str) and not value.strip():
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def render_tier_batch_editor(
    db,
    df: pd.DataFrame,
    *,
    tier_labels: dict[Any, str],
    session_prefix: str,
    title: str = "修改采集等级",
) -> None:
    """Inline editor for tier / tier-0 interval on table rows with token_id."""
    if df.empty or "token_id" not in df.columns:
        return

    cols = ["token_id", "symbol", "tier"]
    if "collect_interval_minutes" in df.columns:
        cols.append("collect_interval_minutes")
    if "tier_locked" in df.columns:
        cols.append("tier_locked")

    base = df[cols].dropna(subset=["token_id"]).drop_duplicates(subset=["token_id"]).copy()
    base["token_id"] = base["token_id"].astype(int)
    base["tier"] = base["tier"].fillna(3).astype(int)
    if "collect_interval_minutes" not in base.columns:
        base["collect_interval_minutes"] = None
    if "tier_locked" not in base.columns:
        base["tier_locked"] = 1

    with st.expander(title, expanded=False):
        st.caption("修改后点击保存；0级需填写采集间隔（分钟），保存后自动锁定。")
        edited = st.data_editor(
            base,
            key=f"{session_prefix}_tier_editor",
            hide_index=True,
            use_container_width=True,
            column_config={
                "token_id": None,
                "symbol": st.column_config.TextColumn("代币", disabled=True),
                "tier": st.column_config.SelectboxColumn(
                    "采集等级",
                    options=TIER_OPTIONS,
                    required=True,
                ),
                "collect_interval_minutes": st.column_config.NumberColumn(
                    "0级间隔(分钟)",
                    min_value=1,
                    max_value=1440,
                    step=1,
                ),
                "tier_locked": st.column_config.CheckboxColumn("锁定", disabled=True),
            },
            disabled=["token_id", "symbol", "tier_locked"],
        )

        if st.button("保存采集等级", key=f"{session_prefix}_tier_save", type="primary"):
            changed = 0
            for _, row in edited.iterrows():
                token_id = int(row["token_id"])
                orig = base[base["token_id"] == token_id].iloc[0]
                new_tier = int(row["tier"])
                old_tier = int(orig["tier"])
                new_interval = _as_optional_int(row.get("collect_interval_minutes"))
                old_interval = _as_optional_int(orig.get("collect_interval_minutes"))
                if new_tier == old_tier and new_interval == old_interval:
                    continue
                with db.connect() as conn:
                    if new_tier == 0:
                        minutes = new_interval or DEFAULT_TIER0_INTERVAL_MINUTES
                        db.set_token_tier(
                            conn,
                            token_id,
                            0,
                            locked=True,
                            collect_interval_minutes=int(minutes),
                        )
                    else:
                        db.set_token_tier(conn, token_id, new_tier, locked=True)
                changed += 1
            if changed:
                st.success(f"已更新 {changed} 个代币的采集等级")
                DashboardReads.invalidate()
                st.rerun()
            else:
                st.info("没有变更")


def render_single_token_tier_editor(
    db,
    token: Any,
    *,
    config: dict,
    tier_labels: dict[Any, str],
    tier0_default_minutes: int,
) -> None:
    """Compact tier editor for single-coin analysis."""
    token_id = int(token["id"])
    current_tier = int(token["tier"] if token["tier"] is not None else 3)
    display_interval = token_collect_interval_minutes(token, config) or tier0_default_minutes

    st.markdown("**采集等级设置**")
    c1, c2, c3 = st.columns([2, 2, 1])
    new_tier = c1.selectbox(
        "等级",
        TIER_OPTIONS,
        index=TIER_OPTIONS.index(current_tier) if current_tier in TIER_OPTIONS else 3,
        format_func=lambda t: tier_labels.get(t, str(t)),
        key=f"analysis_tier_{token_id}",
        label_visibility="collapsed",
    )
    new_interval = None
    if int(new_tier) == 0:
        new_interval = c2.number_input(
            "采集间隔(分钟)",
            min_value=1,
            max_value=1440,
            value=int(display_interval),
            step=1,
            key=f"analysis_interval_{token_id}",
        )
    else:
        c2.caption("非 0 级使用固定等级频率")

    if c3.button("保存", key=f"analysis_tier_save_{token_id}"):
        with db.connect() as conn:
            if int(new_tier) == 0:
                db.set_token_tier(
                    conn,
                    token_id,
                    0,
                    locked=True,
                    collect_interval_minutes=int(new_interval or tier0_default_minutes),
                )
            else:
                db.set_token_tier(conn, token_id, int(new_tier), locked=True)
        st.success(f"已保存 {token['symbol']} → {tier_labels.get(new_tier, new_tier)}")
        DashboardReads.invalidate()
        st.rerun()

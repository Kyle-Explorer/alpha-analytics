from __future__ import annotations

import pandas as pd
import streamlit as st

from dashboard.token_picker import pick_watchlist_candidate


def _fmt_pct(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    return f"{float(value):.2f}"


def _fmt_delta(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    num = float(value)
    sign = "+" if num > 0 else ""
    return f"{sign}{num:.2f}"


def render_watchlist_tab(db, tier_labels: dict):
    st.subheader("Watchlist（持仓结构盯盘）")
    st.caption(
        "加入后默认提升采集优先级。这里展示 Binance Dynamic Info 的分群占比变化"
        "（聪明钱 / KOL / 开发者 / 前十），不是钱包地址流水。"
    )
    with db.connect() as conn:
        all_tokens = db.get_tokens(conn)
        watchlist = db.get_watchlist(conn)
        board = db.get_watchlist_cohort_board(conn)
        watch_ids = {w["id"] for w in watchlist}

    candidates = [t for t in all_tokens if t["id"] not in watch_ids]
    add_token = pick_watchlist_candidate(candidates)
    if st.button("添加到 Watchlist", disabled=add_token is None):
        if add_token is None:
            st.error("请先选择代币")
        else:
            with db.connect() as conn:
                db.add_to_watchlist(conn, add_token["id"])
            st.success(f"已添加 {add_token['symbol']}")
            st.rerun()

    if not board:
        st.info("Watchlist 为空。")
        return

    rows = []
    for item in board:
        is_spot_only = int(item.get("is_spot_only") or 0) == 1
        note = "无 Dynamic Info" if is_spot_only and not item.get("has_cohort_data") else ""
        rows.append(
            {
                "代币": item["symbol"],
                "等级": tier_labels.get(item["tier"], item["tier"]),
                "前十%": _fmt_pct(item.get("top10_pct")),
                "前十Δ2h": _fmt_delta(item.get("top10_pct_delta_2h")),
                "前十Δ1d": _fmt_delta(item.get("top10_pct_delta_1d")),
                "聪明钱%": _fmt_pct(item.get("smart_money_pct")),
                "聪明钱Δ2h": _fmt_delta(item.get("smart_money_pct_delta_2h")),
                "聪明钱Δ1d": _fmt_delta(item.get("smart_money_pct_delta_1d")),
                "KOL%": _fmt_pct(item.get("kol_pct")),
                "KOLΔ2h": _fmt_delta(item.get("kol_pct_delta_2h")),
                "KOLΔ1d": _fmt_delta(item.get("kol_pct_delta_1d")),
                "开发者%": _fmt_pct(item.get("dev_pct")),
                "开发者Δ2h": _fmt_delta(item.get("dev_pct_delta_2h")),
                "开发者Δ1d": _fmt_delta(item.get("dev_pct_delta_1d")),
                "备注": note,
            }
        )
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    st.markdown("#### 管理")
    for item in board:
        c1, c2 = st.columns([4, 1])
        c1.write(f"**{item['symbol']}** | 等级 {tier_labels.get(item['tier'], item['tier'])}")
        if c2.button("移除", key=f"rm_{item['id']}"):
            with db.connect() as conn:
                db.remove_from_watchlist(conn, item["id"])
            st.rerun()

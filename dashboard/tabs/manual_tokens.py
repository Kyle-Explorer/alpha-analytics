from __future__ import annotations

import pandas as pd
import streamlit as st

from collector.fetch_snapshots import fetch_snapshot_for_token
from collector.tier_manager import tier0_default_interval_minutes
from dashboard.recovery import DashboardReads
from dashboard.formatting import format_usd, show_table
from dashboard.token_picker import save_selected_token_id
from db.chain_utils import MANUAL_CHAIN_OPTIONS, contract_input_placeholder


def render_manual_tokens_tab(db, config, labels, *, show_fdv: bool, tier_labels: dict):
    st.subheader("手动添加代币（含已上现货、离开 Alpha 列表的币）")
    st.caption("通过链上合约地址采集 top10 / 地址数 / 价格，与 Alpha 代币同一套分析逻辑。")

    c1, c2, c3 = st.columns(3)
    symbol = c1.text_input("代币符号", placeholder="例如 BMT")
    chain_options = list(MANUAL_CHAIN_OPTIONS.keys())
    chain_id = c2.selectbox(
        "链 ID",
        chain_options,
        format_func=lambda x: MANUAL_CHAIN_OPTIONS.get(x, x),
    )
    contract = c3.text_input(
        "合约地址",
        placeholder=contract_input_placeholder(chain_id),
    )
    tier = st.selectbox(
        "初始采集等级",
        [0, 1, 2, 3, 4],
        format_func=lambda t: tier_labels.get(t, str(t)),
    )
    tier0_default = tier0_default_interval_minutes(config)
    if tier == 0:
        collect_minutes = st.number_input(
            "采集间隔（分钟）",
            min_value=1,
            max_value=1440,
            value=tier0_default,
            step=1,
        )
        st.caption("0级不参与自动分级，将自动锁定等级。")
        lock_tier = True
    else:
        collect_minutes = None
        lock_tier = st.checkbox("锁定等级（不参与自动调级）", value=True)

    if contract.strip():
        try:
            with db.connect() as conn:
                existing = db.get_token_by_contract(conn, chain_id, contract.strip())
        except Exception as exc:
            existing = None
            st.warning(f"查询已有合约失败：{exc}")
        if existing:
            is_manual = int(existing["is_manual"] or 0)
            offline = int(existing["offline"] or 0)
            if is_manual:
                kind = "手动跟踪中"
                hint = "该币已在手动跟踪列表，可直接在单币分析搜索。"
            elif offline:
                kind = "Alpha·已离开（未手动跟踪）"
                hint = (
                    "可在「单币分析」搜索 symbol 查看历史数据；"
                    "如需恢复采集请点击下方「添加并跟踪」。"
                )
            else:
                kind = "Alpha 跟踪中"
                hint = "该合约已在系统中，可直接在单币分析搜索。"
            st.info(
                f"该合约已在系统中：**{existing['symbol']}**（{kind}）。{hint}"
            )

    if st.button("添加并跟踪", type="primary"):
        if not symbol or not contract:
            st.error("请填写符号和合约地址")
        else:
            try:
                with db.connect() as conn:
                    token_id, existed = db.add_custom_token(
                        conn,
                        symbol,
                        chain_id,
                        contract,
                        tier=tier,
                        tier_locked=lock_tier,
                        collect_interval_minutes=collect_minutes,
                    )
                    db.add_to_watchlist(conn, token_id)
                    saved = db.get_token_by_id(conn, token_id)
                save_selected_token_id(db, token_id)
                with st.spinner(f"正在拉取 {saved['symbol']} 最新数据..."):
                    snapshot = fetch_snapshot_for_token(db, config, token_id)
                msg = f"已拉取：价格 {snapshot.get('price') or '—'}"
                if snapshot.get("top10_pct") is not None:
                    msg += f"，top10 {snapshot['top10_pct']:.2f}%"
                if snapshot.get("market_cap") is not None:
                    msg += f"，流通市值 {format_usd(snapshot['market_cap'])}"
                if existed:
                    if saved and saved["symbol"].upper() != symbol.strip().upper():
                        st.success(
                            f"合约已存在，已升级为手动跟踪 **{saved['symbol']}**（保留官方 symbol，非 {symbol.upper()}）。{msg}"
                        )
                    else:
                        st.success(f"{saved['symbol']} 已升级为重点跟踪。{msg}")
                else:
                    st.success(f"已添加 {saved['symbol']}。{msg}")
                DashboardReads.invalidate()
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    with db.connect() as conn:
        custom_tokens = conn.execute(
            "SELECT * FROM tokens WHERE is_manual = 1 AND is_stock = 0 ORDER BY symbol"
        ).fetchall()
    if custom_tokens:
        st.markdown("**已手动跟踪的代币**")
        with db.connect() as conn:
            rows = []
            for t in custom_tokens:
                snap = conn.execute(
                    """
                    SELECT market_cap, fdv, circulation_rate, top10_pct, captured_at
                    FROM snapshots WHERE token_id = ?
                    ORDER BY captured_at DESC LIMIT 1
                    """,
                    (t["id"],),
                ).fetchone()
                row = dict(t)
                if snap:
                    row.update(dict(snap))
                rows.append(row)
        show_cols = ["symbol", "tier", "collect_interval_minutes", "top10_pct", "market_cap", "circulation_rate"]
        if show_fdv:
            show_cols.append("fdv")
        show_cols.extend(["captured_at", "source_type"])
        show_table(
            pd.DataFrame(rows)[[c for c in show_cols if c in pd.DataFrame(rows).columns]],
            labels,
            ["tier", "source_type"],
        )

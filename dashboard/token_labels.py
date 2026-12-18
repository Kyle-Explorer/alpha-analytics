from __future__ import annotations

import streamlit as st

from dashboard.token_picker import save_selected_token_id
from dashboard.nav import NAV_PAGE_ANALYSIS, NAV_PENDING_KEY, NAV_PAGES

REASON_TYPE_LABELS = {
    "rebrand_migration": "品牌/代币迁移",
    "contract_migration": "合约迁移",
    "alpha_relisted_as_new_token": "新 Alpha 条目替换",
    "graduated_spot": "毕业上现货",
    "graduated_futures": "合约上线",
    "trading_paused": "交易暂停（待恢复）",
    "alpha_removed_trading_active": "离开 Alpha，仍可交易",
    "alpha_removed_unverified": "原因待核实",
    "manual_verified": "人工确认",
    "review_possible_graduated_spot": "待确认·疑似毕业现货",
    "review_possible_delist": "待确认·疑似下架",
    "review_duplicate_symbol": "待确认·同名重复",
    "review_zombie_ambiguous": "待确认·僵尸身份不明",
}

CONFIDENCE_LABELS = {
    "verified": "已确认",
    "high": "高",
    "medium": "中",
    "low": "低",
}


SOURCE_TYPE_LABELS = {
    "alpha": "链上/Alpha",
    "manual": "手动",
    "custom": "手动",
    "spot_universe": "现货",
}

SPOT_SOURCE_LABELS = {
    "market_cap_top200": "市值Top200",
    "spot_listing_2026": "2026新上现货",
    "pre_listing_announcement": "公告提前检测",
    "new_listing_detected": "每日新上币",
}


def token_source_label(token: dict) -> str:
    if int(token.get("graduated_spot") or 0) == 1:
        pair = token.get("spot_pair") or ""
        suffix = f" · {pair}" if pair else ""
        if int(token.get("is_spot_only") or 0) == 1:
            return f"已毕业·现货价{suffix}"
        return f"已毕业·现货{suffix}"
    if int(token.get("is_manual") or 0) == 1:
        return SOURCE_TYPE_LABELS["manual"]
    source = token.get("source_type") or "alpha"
    base = SOURCE_TYPE_LABELS.get(source, source)
    spot_kind = token.get("spot_source_kind")
    if spot_kind:
        kind_label = SPOT_SOURCE_LABELS.get(spot_kind, spot_kind)
        return f"{base} · {kind_label}"
    if int(token.get("is_spot_only") or 0) == 1:
        kind = SPOT_SOURCE_LABELS.get(spot_kind, spot_kind) if spot_kind else "Binance Spot"
        return f"现货 · {kind}"
    return base


def lifecycle_reason_label(row: dict) -> str:
    if row.get("reason_label"):
        return row["reason_label"]
    reason_type = row.get("reason_type")
    if reason_type:
        return REASON_TYPE_LABELS.get(reason_type, reason_type)
    return "原因待判定"


def render_lifecycle_reason_card(db, token_id: int) -> None:
    with db.connect() as conn:
        reason = db.get_lifecycle_reason(conn, token_id)
    if not reason:
        return
    st.info(f"**离开原因：** {lifecycle_reason_label(reason)}")
    c1, c2, c3 = st.columns(3)
    c1.caption(f"置信度：{CONFIDENCE_LABELS.get(reason.get('confidence'), reason.get('confidence', '—'))}")
    if reason.get("related_symbol"):
        c2.caption(f"相关活跃条目：{reason['related_symbol']}")
    if reason.get("evidence_source"):
        c3.caption(f"证据来源：{reason['evidence_source']}")
    if reason.get("evidence_url"):
        st.markdown(f"[{reason.get('evidence_title') or '查看证据'}]({reason['evidence_url']})")


def open_token_in_analysis(db, token_id: int, symbol: str) -> None:
    save_selected_token_id(db, token_id)
    st.session_state["analysis_search"] = ""
    if NAV_PAGE_ANALYSIS in NAV_PAGES:
        st.session_state[NAV_PENDING_KEY] = NAV_PAGE_ANALYSIS
    st.rerun()


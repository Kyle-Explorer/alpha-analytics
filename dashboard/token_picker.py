from __future__ import annotations

import json
from typing import Any

import streamlit as st

from db.backends import transient_turso_error
from db.dashboard_reads import dashboard_read

SELECTED_TOKEN_META_KEY = "dashboard_selected_token_id"
TOKEN_VIEW_COUNTS_META_KEY = "dashboard_token_view_counts"
FREQUENT_TOKEN_LIMIT = 50


def load_token_view_counts(db) -> dict[int, int]:
    with dashboard_read(db) as conn:
        raw = db.get_meta(conn, TOKEN_VIEW_COUNTS_META_KEY)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return {int(k): int(v) for k, v in data.items() if str(k).isdigit() and v}


def save_token_view_counts(db, counts: dict[int, int]) -> None:
    payload = {str(k): int(v) for k, v in counts.items()}
    with db.connect() as conn:
        db.set_meta(conn, TOKEN_VIEW_COUNTS_META_KEY, json.dumps(payload, ensure_ascii=False))


def increment_token_view_count(db, token_id: int) -> None:
    counts = load_token_view_counts(db)
    counts[int(token_id)] = counts.get(int(token_id), 0) + 1
    save_token_view_counts(db, counts)


def top_viewed_tokens(db, tokens: list, *, limit: int = FREQUENT_TOKEN_LIMIT) -> list[tuple[Any, int]]:
    """Top N by view count, displayed in alphabetical order."""
    counts = load_token_view_counts(db)
    by_id = {int(t["id"]): t for t in tokens}
    ranked = sorted(
        ((by_id[tid], cnt) for tid, cnt in counts.items() if tid in by_id),
        key=lambda item: (-item[1], (item[0]["symbol"] or "").upper()),
    )[:limit]
    return sorted(ranked, key=lambda item: (item[0]["symbol"] or "").upper())


def _inject_freq_chip_styles(scope_key: str) -> None:
    st.markdown(
        f"""
        <style>
        .freq-chips-row [data-testid="stHorizontalBlock"] {{
            flex-wrap: wrap !important;
            gap: 0.28rem 0.55rem !important;
            align-items: center !important;
        }}
        .freq-chips-row [data-testid="column"] {{
            flex: 0 0 auto !important;
            width: max-content !important;
            min-width: 0 !important;
            max-width: none !important;
        }}
        [class*="st-key-{scope_key}_freq_chip_"] > div > [data-testid="stHorizontalBlock"] {{
            gap: 0 !important;
            width: max-content !important;
            flex-wrap: nowrap !important;
        }}
        [class*="st-key-{scope_key}_freq_open_"] button {{
            padding: 0.18rem 0.4rem !important;
            min-height: 1.65rem !important;
            height: 1.65rem !important;
            width: 4.1rem !important;
            min-width: 4.1rem !important;
            max-width: 4.1rem !important;
            font-size: 0.8rem !important;
            white-space: nowrap !important;
        }}
        [class*="st-key-{scope_key}_freq_open_"] button p {{
            white-space: nowrap !important;
            overflow: hidden !important;
            text-overflow: ellipsis !important;
        }}
        [class*="st-key-{scope_key}_freq_cnt_"] {{
            display: flex !important;
            align-items: center !important;
            padding: 0 0.12rem 0 0.08rem !important;
            margin: 0 !important;
            min-width: 0 !important;
            width: auto !important;
            flex: 0 0 auto !important;
        }}
        [class*="st-key-{scope_key}_freq_cnt_"] .freq-view-count {{
            color: #58a6ff !important;
            font-size: 0.72rem !important;
            font-weight: 600 !important;
            line-height: 1 !important;
            opacity: 0.92 !important;
            user-select: none !important;
        }}
        [class*="st-key-{scope_key}_freq_rm_"] {{
            margin-left: -0.02rem !important;
            margin-right: 0 !important;
            padding-left: 0 !important;
            width: auto !important;
            flex: 0 0 auto !important;
        }}
        [class*="st-key-{scope_key}_freq_rm_"] button {{
            border: none !important;
            background: transparent !important;
            padding: 0 !important;
            margin: 0 !important;
            min-height: 1.1rem !important;
            height: 1.1rem !important;
            width: 0.85rem !important;
            min-width: 0.85rem !important;
            font-size: 0.78rem !important;
            line-height: 1 !important;
            color: rgba(255, 255, 255, 0.34) !important;
            box-shadow: none !important;
        }}
        [class*="st-key-{scope_key}_freq_rm_"] button:hover {{
            color: #ff6b6b !important;
            background: transparent !important;
            border: none !important;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def _record_view_if_switched(db, token_id: int, scope_key: str) -> None:
    session_key = f"{scope_key}_last_counted_view"
    if st.session_state.get(session_key) == token_id:
        return
    st.session_state[session_key] = token_id
    try:
        increment_token_view_count(db, token_id)
    except ValueError as exc:
        if not transient_turso_error(exc):
            raise
        st.caption("本次浏览次数未确认保存。")


def render_frequent_token_quick_picks(
    db,
    tokens: list,
    *,
    scope_key: str,
    limit: int = FREQUENT_TOKEN_LIMIT,
) -> None:
    try:
        ranked = top_viewed_tokens(db, tokens, limit=limit)
    except ValueError as exc:
        if not transient_turso_error(exc):
            raise
        st.caption("常看列表暂不可用，仍可搜索代币。")
        return
    pending_key = f"{scope_key}_freq_remove_pending"
    pending_id = st.session_state.get(pending_key)

    if pending_id is not None:
        by_id = {int(t["id"]): t for t in tokens}
        pending_token = by_id.get(int(pending_id))
        pending_symbol = pending_token["symbol"] if pending_token else str(pending_id)
        st.warning(f"确认从常看列表移除 **{pending_symbol}**？（不会删除代币数据）")
        c1, c2, _ = st.columns([1, 1, 4])
        if c1.button("确认移除", key=f"{scope_key}_freq_remove_confirm", type="primary"):
            remove_token_view_count(db, int(pending_id))
            st.session_state.pop(pending_key, None)
            st.rerun()
        if c2.button("取消", key=f"{scope_key}_freq_remove_cancel"):
            st.session_state.pop(pending_key, None)
            st.rerun()
        return

    if not ranked:
        st.caption("常看代币会在你查看后自动累计，最多显示 50 个。")
        return

    _inject_freq_chip_styles(scope_key)
    st.caption("常看代币（按字母排序 · 点击打开 · ✕ 移除）")

    cols_per_row = 8
    with st.container():
        st.markdown('<div class="freq-chips-row"></div>', unsafe_allow_html=True)
        for row_start in range(0, len(ranked), cols_per_row):
            row_items = ranked[row_start : row_start + cols_per_row]
            cols = st.columns(len(row_items), gap="small")
            for col, (token, count) in zip(cols, row_items):
                token_id = int(token["id"])
                symbol = token["symbol"]
                with col:
                    with st.container(key=f"{scope_key}_freq_chip_{token_id}"):
                        chip_sym, chip_cnt, chip_rm = st.columns(
                            [24, 3, 2],
                            gap="small",
                            vertical_alignment="center",
                        )
                        with chip_sym:
                            if st.button(
                                symbol,
                                key=f"{scope_key}_freq_open_{token_id}",
                                type="secondary",
                                help=f"打开 {symbol}（已查看 {count} 次）",
                            ):
                                st.session_state[f"{scope_key}_search"] = ""
                                save_selected_token_id(db, token_id)
                                _record_view_if_switched(db, token_id, scope_key)
                                st.rerun()
                        with chip_cnt:
                            with st.container(key=f"{scope_key}_freq_cnt_{token_id}"):
                                st.markdown(
                                    f'<span class="freq-view-count">{count}</span>',
                                    unsafe_allow_html=True,
                                )
                        with chip_rm:
                            if st.button(
                                "✕",
                                key=f"{scope_key}_freq_rm_{token_id}",
                                type="tertiary",
                                help=f"从常看列表移除 {symbol}",
                            ):
                                st.session_state[pending_key] = token_id
                                st.rerun()


def _active_replacement_id(conn, token_id: int) -> int | None:
    """If a remembered token was archived as a contract replacement, use the new token."""
    row = conn.execute(
        """
        SELECT related_token_id FROM token_lifecycle_reasons
        WHERE token_id = ? AND reason_type = 'contract_replacement'
          AND resolved_by = 'manual'
          AND related_token_id IS NOT NULL
        """,
        (token_id,),
    ).fetchone()
    if not row:
        return None
    related_id = int(row["related_token_id"])
    active = conn.execute(
        "SELECT 1 FROM tokens WHERE id = ? AND COALESCE(offline, 0) = 0 AND is_stock = 0",
        (related_id,),
    ).fetchone()
    return related_id if active else None


def load_selected_token_id(db) -> int | None:
    with dashboard_read(db) as conn:
        raw = db.get_meta(conn, SELECTED_TOKEN_META_KEY)
        if raw and str(raw).isdigit():
            preferred = int(raw)
            replacement = _active_replacement_id(conn, preferred)
            return replacement if replacement is not None else preferred
    return None


def save_selected_token_id(db, token_id: int) -> None:
    if st.session_state.get("selected_token_id") == token_id:
        return
    st.session_state["selected_token_id"] = token_id
    try:
        with db.connect() as conn:
            db.set_meta(conn, SELECTED_TOKEN_META_KEY, str(token_id))
    except ValueError as exc:
        if not transient_turso_error(exc):
            raise
        st.caption("已在本次会话切换代币，云端偏好未确认保存。")


def token_label(token: Any) -> str:
    row = dict(token)
    symbol = row["symbol"]
    if int(row.get("graduated_spot") or 0) == 1:
        return f"{symbol} (已毕业·现货)"
    if int(row.get("is_manual") or 0) == 1:
        return f"{symbol} (手动)"
    if int(row.get("is_spot_only") or 0) == 1:
        return f"{symbol} (现货)"
    if row.get("source_type") == "spot_universe":
        return f"{symbol} (现货池)"
    if int(row.get("offline") or 0) == 1:
        return f"{symbol} (Alpha·已离开)"
    return f"{symbol} (链上/Alpha)"


def remove_token_view_count(db, token_id: int) -> None:
    counts = load_token_view_counts(db)
    if int(token_id) in counts:
        del counts[int(token_id)]
        save_token_view_counts(db, counts)


def _token_source_priority(token: Any) -> int:
    """Lower = preferred in search results (spot before legacy Alpha duplicates)."""
    row = dict(token)
    if int(row.get("graduated_spot") or 0) == 1:
        return 0
    if int(row.get("is_spot_only") or 0) == 1:
        return 0
    if row.get("source_type") == "spot_universe":
        return 1
    if int(row.get("is_manual") or 0) == 1:
        return 2
    if int(row.get("offline") or 0) == 1:
        return 4
    return 3


def _match_rank(token: Any, query: str) -> tuple[int, int, int, int, str]:
    """Lower = better match. Exact > prefix > substring; shorter symbol wins ties."""
    q = query.strip().upper()
    sym = (token["symbol"] or "").upper()
    source_pri = _token_source_priority(token)
    if sym == q:
        return (0, 0, 0, source_pri, sym)
    if sym.startswith(q):
        return (1, len(sym) - len(q), 0, source_pri, sym)
    idx = sym.find(q)
    return (2, idx if idx >= 0 else 99, len(sym), source_pri, sym)


def _filter_tokens(tokens: list, search: str) -> list:
    q = search.strip().upper()
    if not q:
        return tokens
    matched = [t for t in tokens if q in (t["symbol"] or "").upper()]
    return sorted(matched, key=lambda t: _match_rank(t, q))


def pick_token(
    db,
    tokens: list,
    *,
    scope_key: str,
    label: str = "选择代币",
    remember: bool = True,
    track_views: bool = False,
    frequent_limit: int = FREQUENT_TOKEN_LIMIT,
    defer_writes: bool = False,
) -> Any | None:
    """Searchable token picker with cross-session memory."""
    if defer_writes:
        st.session_state.pop(f"{scope_key}_pending_view", None)
    if not tokens:
        return None

    if track_views and frequent_limit > 0:
        render_frequent_token_quick_picks(
            db, tokens, scope_key=scope_key, limit=frequent_limit
        )

    by_id = {int(t["id"]): t for t in tokens}
    preferred_id = st.session_state.get("selected_token_id")
    if preferred_id is None and remember:
        try:
            preferred_id = load_selected_token_id(db)
        except ValueError as exc:
            if not transient_turso_error(exc):
                raise
            st.caption("上次选择暂不可用，请核对当前币种。")
            remember = False
            track_views = False
    if preferred_id in by_id:
        pref = dict(by_id[preferred_id])
        if not int(pref.get("is_spot_only") or 0):
            sym = (pref.get("symbol") or "").upper()
            spot_alt = next(
                (
                    t
                    for t in tokens
                    if (t["symbol"] or "").upper() == sym and int(t["is_spot_only"] or 0) == 1
                ),
                None,
            )
            if spot_alt is not None:
                preferred_id = int(spot_alt["id"])
    if preferred_id not in by_id:
        preferred_id = int(tokens[0]["id"])

    search = st.text_input(
        "搜索 symbol",
        key=f"{scope_key}_search",
        placeholder="输入 symbol 过滤；支持现货、链上/Alpha、已离开 Alpha 条目",
    )

    if search.strip():
        filtered = _filter_tokens(tokens, search)
        if not filtered:
            st.warning(f"未找到匹配「{search}」的代币")
            st.caption(
                "若该币已离开 Alpha 列表，请确认采集器已同步；"
                "也可在「手动代币」页按合约地址添加并跟踪。"
            )
            return None
        best_rank = _match_rank(filtered[0], search)
        ties = [t for t in filtered if _match_rank(t, search) == best_rank]
        if len(ties) == 1:
            picked_id = int(ties[0]["id"])
            st.caption(f"**已匹配：** {token_label(ties[0])}")
        elif len(ties) <= 25:
            tie_labels = [token_label(t) for t in ties]
            tie_ids = [int(t["id"]) for t in ties]
            picked_label = st.radio(
                f"「{search.strip().upper()}」最佳匹配",
                tie_labels,
                index=0,
                key=f"{scope_key}_radio",
            )
            picked_id = tie_ids[tie_labels.index(picked_label)]
        else:
            st.caption(
                f"「{search.strip().upper()}」匹配 {len(ties)} 个同类结果，已打开最佳匹配；"
                f"另有 {len(filtered) - len(ties)} 个较弱匹配未列出"
            )
            tie_labels = [token_label(t) for t in ties[:30]]
            tie_ids = [int(t["id"]) for t in ties[:30]]
            picked_label = st.selectbox(
                f"「{search.strip().upper()}」最佳匹配",
                tie_labels,
                index=0,
                key=f"{scope_key}_select",
            )
            picked_id = tie_ids[tie_labels.index(picked_label)]
    elif preferred_id in by_id:
        filtered = [by_id[preferred_id]]
        st.caption(f"**当前代币：** {token_label(by_id[preferred_id])}（输入 symbol 可切换）")
        picked_id = preferred_id
    else:
        filtered = tokens
        labels = [token_label(t) for t in filtered]
        ids = [int(t["id"]) for t in filtered]
        default_index = 0

        if len(filtered) == 1:
            picked_id = ids[0]
            st.caption(f"已选择：{labels[0]}")
        elif len(filtered) <= 25:
            picked_label = st.radio(label, labels, index=default_index, key=f"{scope_key}_radio")
            picked_id = ids[labels.index(picked_label)]
        else:
            st.caption(f"匹配 {len(filtered)} 个代币，请继续输入以缩小范围")
            picked_label = st.selectbox(label, labels, index=default_index, key=f"{scope_key}_select")
            picked_id = ids[labels.index(picked_label)]

    if not defer_writes:
        if remember:
            save_selected_token_id(db, picked_id)
        if track_views:
            _record_view_if_switched(db, picked_id, scope_key)
    elif remember and track_views:
        st.session_state[f"{scope_key}_pending_view"] = picked_id

    return by_id[picked_id]


def save_pending_view(db, scope_key: str):
    picked_id = st.session_state.pop(f"{scope_key}_pending_view", None)
    if picked_id is not None:
        save_selected_token_id(db, picked_id)
        _record_view_if_switched(db, picked_id, scope_key)


def pick_watchlist_candidate(
    candidates: list,
    *,
    scope_key: str = "watchlist_add",
    label: str = "选择要添加的代币",
) -> Any | None:
    """Search-first picker for Watchlist add flow."""
    if not candidates:
        return None

    search = st.text_input(
        "搜索 symbol",
        key=f"{scope_key}_search",
        placeholder="输入 symbol，如 OPG",
    )
    filtered = _filter_tokens(candidates, search) if search.strip() else candidates[:30]
    if search.strip() and not filtered:
        st.warning(f"未找到匹配「{search}」的代币")
        return None

    labels = [token_label(t) for t in filtered]
    ids = [int(t["id"]) for t in filtered]

    if len(filtered) == 1:
        st.caption(f"将添加：{labels[0]}")
        return filtered[0]

    if len(filtered) <= 25:
        picked_label = st.radio(label, labels, key=f"{scope_key}_radio")
        return filtered[labels.index(picked_label)]

    st.caption(f"显示前 30 个，匹配 {len(filtered)} 个 — 请继续输入缩小范围")
    shown = filtered[:30]
    shown_labels = [token_label(t) for t in shown]
    picked_label = st.selectbox(label, shown_labels, key=f"{scope_key}_select")
    return shown[shown_labels.index(picked_label)]

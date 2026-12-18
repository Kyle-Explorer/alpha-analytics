from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from collector.alpha_spot_graduation import (
    archive_zombie_token,
    graduate_token,
    list_pending_reviews,
)
from dashboard.token_labels import (
    CONFIDENCE_LABELS,
    lifecycle_reason_label,
    open_token_in_analysis,
)
from db.models import load_config
from db.timezone import now_iso


def _resolve_manual(conn, token_id: int, *, note: str) -> None:
    conn.execute(
        """
        UPDATE token_lifecycle_reasons
        SET resolved_by = 'manual', resolved_at = ?,
            details_json = CASE
                WHEN details_json IS NULL OR details_json = '' THEN ?
                ELSE details_json
            END
        WHERE token_id = ?
        """,
        (
            now_iso(),
            json.dumps({"manual_note": note}, ensure_ascii=False),
            token_id,
        ),
    )


def render_alpha_leave_reasons_tab(db) -> None:
    st.subheader("Alpha 离开原因")
    st.caption(
        "以下代币被 Binance Alpha API 标记为 offline。"
        "offline 只表示 Alpha 列表状态，不等于停采："
        "0–1 级继续原频率采集；已有历史快照的代币会继续探测。"
        "原因由公告、交易状态、相关活跃条目和人工校正综合判定。"
        "自动判断不确定时会进入「待确认」，请手动点选。"
        "对已有采集记录的 0–1 级代币，请勿轻易点「确认僵尸/归档」，以免永久停采。"
    )

    config = load_config()
    view = st.radio(
        "视图",
        ["全部离开", "待确认"],
        horizontal=True,
        key="alpha_leave_view",
    )

    with db.connect() as conn:
        if view == "待确认":
            rows = list_pending_reviews(conn, limit=200)
        else:
            rows = db.get_offline_alpha_with_reasons(conn)

    if not rows:
        st.info("当前没有条目。" if view == "全部离开" else "当前没有待确认条目。")
        return

    if view == "待确认":
        st.metric("待确认数量", len(rows))
        for row in rows:
            token_id = int(row["token_id"] if "token_id" in row else row["id"])
            symbol = row.get("symbol") or "?"
            with st.expander(
                f"{symbol} · {lifecycle_reason_label(row)}",
                expanded=False,
            ):
                st.write(
                    f"置信度：{CONFIDENCE_LABELS.get(row.get('confidence'), row.get('confidence') or '—')}"
                )
                st.write(f"现货对：{row.get('spot_pair') or '—'}")
                details = row.get("details_json")
                if details:
                    st.caption(str(details)[:500])
                c1, c2, c3, c4 = st.columns(4)
                if c1.button("确认已毕业现货", key=f"rev_grad_{token_id}"):
                    with db.connect() as conn:
                        pair = (row.get("spot_pair") or f"{symbol}USDT").upper()
                        graduate_token(
                            db,
                            conn,
                            token_id,
                            spot_pair=pair,
                            spot_listed_at=row.get("spot_listed_at"),
                            config=config,
                            resolved_by="manual",
                        )
                    st.success(f"{symbol} 已标记为毕业现货")
                    st.rerun()
                if c2.button("确认僵尸/归档", key=f"rev_arch_{token_id}"):
                    snap_n = int(row.get("snapshot_count") or 0)
                    tier_n = int(row.get("tier") if row.get("tier") is not None else 9)
                    if snap_n > 0 and tier_n <= 1:
                        st.warning(
                            f"{symbol} 为 0–1 级且已有快照；归档会永久停采。"
                            "若只是暂停交易，请改用「暂缓观察」或人工标注交易暂停。"
                        )
                    with db.connect() as conn:
                        archive_zombie_token(
                            db, conn, token_id, resolved_by="manual"
                        )
                    st.success(f"{symbol} 已归档")
                    st.rerun()
                if c3.button("暂缓观察", key=f"rev_snooze_{token_id}"):
                    with db.connect() as conn:
                        raw = row.get("details_json") or "{}"
                        try:
                            details_obj = json.loads(raw) if isinstance(raw, str) else {}
                        except json.JSONDecodeError:
                            details_obj = {}
                        details_obj["snooze_until"] = now_iso()
                        conn.execute(
                            """
                            UPDATE token_lifecycle_reasons
                            SET details_json = ?, resolved_at = ?
                            WHERE token_id = ?
                            """,
                            (
                                json.dumps(details_obj, ensure_ascii=False),
                                now_iso(),
                                token_id,
                            ),
                        )
                    st.info(f"{symbol} 已标记暂缓（仍待确认）")
                    st.rerun()
                if c4.button("查看历史", key=f"rev_view_{token_id}"):
                    open_token_in_analysis(db, token_id, symbol)
                    st.rerun()
        return

    unverified = sum(1 for r in rows if r.get("reason_type") == "alpha_removed_unverified")
    st.metric("离开 Alpha 数量", len(rows))
    if unverified:
        st.warning(f"其中 {unverified} 个原因仍待核实。")

    table_rows = []
    for row in rows:
        trading_bits = []
        if int(row.get("has_futures") or 0) == 1:
            trading_bits.append("合约")
        if int(row.get("listing_cex") or 0) == 1 or row.get("spot_listed_at"):
            trading_bits.append("现货")
        table_rows.append(
            {
                "symbol": row["symbol"],
                "判定原因": lifecycle_reason_label(row),
                "置信度": CONFIDENCE_LABELS.get(row.get("confidence"), row.get("confidence") or "—"),
                "证据来源": row.get("evidence_source") or "—",
                "相关活跃条目": row.get("related_symbol") or "—",
                "交易证据": " / ".join(trading_bits) if trading_bits else "—",
                "最后采集": row.get("last_collected_at") or row.get("last_snapshot_at") or "—",
                "历史快照数": int(row.get("snapshot_count") or 0),
            }
        )
    st.dataframe(pd.DataFrame(table_rows), use_container_width=True, hide_index=True)

    st.markdown("#### 查看历史 / 证据")
    search = st.text_input("搜索 symbol", placeholder="输入 symbol 筛选", key="leave_reason_search")
    filtered = rows
    if search.strip():
        q = search.strip().upper()
        filtered = [r for r in rows if q in r["symbol"].upper()]

    for row in filtered[:50]:
        c1, c2, c3, c4, c5 = st.columns([2, 3, 2, 2, 1])
        c1.write(f"**{row['symbol']}**")
        c2.write(lifecycle_reason_label(row))
        c3.write(CONFIDENCE_LABELS.get(row.get("confidence"), row.get("confidence") or "—"))
        if row.get("evidence_url"):
            c4.markdown(f"[证据]({row['evidence_url']})")
        else:
            c4.write("—")
        if c5.button("查看历史", key=f"leave_view_{row['id']}"):
            open_token_in_analysis(db, int(row["id"]), row["symbol"])
            st.rerun()

    if len(filtered) > 50:
        st.caption(f"显示前 50 个，共 {len(filtered)} 个 — 请用搜索框缩小范围。")

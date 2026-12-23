from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.cloud_cycle import QUALITY
from collector.tier_manager import is_in_bootstrap
from dashboard.bootstrap import init_db
from dashboard.db_cache import dashboard_metadata, metadata_revision
from dashboard.nav import apply_pending_navigation
from dashboard.recovery import DashboardReads
from dashboard.sidebar_chrome import inject_sidebar_chrome
from dashboard.sidebar_nav import render_sidebar_nav, render_sidebar_options
from dashboard.analysis_navigation import parse_analysis_jump_params
from dashboard.token_labels import open_token_in_analysis
from dashboard.tabs.ahr999_cycle import render_ahr999_cycle_tab
from dashboard.tabs.alpha_leave import render_alpha_leave_reasons_tab
from dashboard.tabs.analysis import render_analysis_tab
from dashboard.tabs.futures_probability import render_futures_probability_tab
from dashboard.tabs.manual_tokens import render_manual_tokens_tab
from dashboard.tabs.overview import render_overview_tab
from dashboard.tabs.recent_listings import render_recent_listings_tab
from dashboard.tabs.spot_universe import render_spot_universe_tab
from dashboard.tabs.strategy_boards import render_strategy_boards_tab
from dashboard.tabs.tier_management import render_tier_management_tab
from dashboard.tabs.watchlist import render_watchlist_tab
from db.backends import TursoReadError, dashboard_connections, transient_turso_error
from db.dashboard_reads import DashboardAccessError, DashboardQueryError, dashboard_http, dashboard_read
from db.timezone import now_datetime, parse_ts


def _apply_analysis_jump_from_query(db) -> None:
    parsed = parse_analysis_jump_params(st.query_params)
    if parsed is None:
        return
    token_id, symbol = parsed
    st.query_params.clear()
    open_token_in_analysis(db, token_id, symbol)


def main() -> None:
    st.set_page_config(
        page_title="Crypto Analytics",
        page_icon="📈",
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    inject_sidebar_chrome()
    st.title("虚拟币数据分析")
    st.caption("覆盖 Alpha 链上、Binance 现货、手动代币 — 分级采集与单币分析")

    try:
        with dashboard_connections(), dashboard_http():
            _render_dashboard()
    except DashboardQueryError as exc:
        if not any(part in str(exc).lower() for part in ("no such table", "no such column")):
            raise
        st.error("Turso 缺少看板所需的表或字段。请核对数据库地址和采集端的初始化或迁移结果。")
        st.button("重新连接 Turso", key="retry_turso")
    except DashboardAccessError as exc:
        st.error(f"Turso 拒绝了看板读取请求（HTTP {exc}），请检查数据库地址和访问权限。")
    except ValueError as exc:
        if not transient_turso_error(exc):
            raise
        if isinstance(exc, TursoReadError):
            st.error("Turso 读取超时或连接中断，当前没有可用的缓存。请重新连接。")
        else:
            st.error("暂时无法连接 Turso，部分数据未加载。若刚才提交了修改，请在重连后核对保存结果。")
        st.button("重新连接 Turso", key="retry_turso")


def _render_dashboard() -> None:
    db, config, labels = init_db()
    reads = DashboardReads(db)
    _apply_analysis_jump_from_query(db)
    strategy = config.get("strategy", {})
    top10_min = strategy.get("top10_min_pct", 95.0)
    phase_labels = (labels.get("enums") or {}).get("phase") or {}
    tier_labels = (labels.get("enums") or {}).get("tier") or {}

    page = apply_pending_navigation(st.session_state)

    with st.sidebar:
        render_sidebar_nav(page)
        show_fdv = render_sidebar_options()

    try:
        with st.spinner("正在读取采集状态…"), dashboard_read(db) as conn:
            if db.uses_turso:
                meta = dashboard_metadata(conn)
                reads.revision = metadata_revision(meta)
                bootstrap_started = meta.get("bootstrap_started_at")
                started = parse_ts(bootstrap_started)
                days = config.get("collector", {}).get("bootstrap_days", 7)
                bootstrap = bool(started and now_datetime() < started + timedelta(days=days))
                try:
                    quality = json.loads(meta.get(QUALITY) or "null")
                except json.JSONDecodeError:
                    quality = None
            else:
                bootstrap = is_in_bootstrap(conn, db, config)
                bootstrap_started = db.get_meta(conn, "bootstrap_started_at")
                quality = None
    except ValueError as exc:
        if not db.uses_turso or not transient_turso_error(exc):
            raise
        # Optional collector status must not prevent loading the actual page.
        st.warning("暂时无法读取采集状态，请核对页面中的数据时间。")
        bootstrap, quality = None, None
        reads.offline = True

    if quality and quality["degraded"]:
        st.warning(
            f"最近一轮数据不完整（{quality['captured_at']}）。"
            f"实际采集 {quality['captured']}/{quality['due']}，另有 {quality['deferred_spot']} 个现货币推迟。"
            + ("合约目录不可用，合约状态可能沿用历史值。" if not quality["futures_ok"] else "")
            + "请核对各币的快照时间与评分时间。"
        )
    if quality and quality.get("coverage"):
        cov = quality["coverage"]
        st.caption(
            f"本轮合约 {cov.get('contracts', 0)} 个，状态未知 {cov.get('unknown', 0)} 个。"
            f"实时费率 {cov.get('funding_rate', 0)}，美元持仓量 {cov.get('futures_open_interest', 0)}，"
            f"账户多空比 {cov.get('futures_ls_account_ratio', 0)}，"
            f"大户持仓比 {cov.get('futures_ls_position_ratio', 0)}，Coinalyze 补充 {cov.get('fallback', 0)} 个。"
        )
    if bootstrap:
        st.info(
            f"当前处于 **全量采集期**（自 {bootstrap_started or '刚启动'} 起 7 天内），"
            "用于建立分级基线。之后将按等级低频采集。"
        )

    if page == "数据概览":
        render_overview_tab(
            db,
            labels,
            reads=reads,
            top10_min=top10_min,
            bootstrap=bootstrap,
            show_fdv=show_fdv,
            tier_labels=tier_labels,
        )
    elif page == "单币分析":
        render_analysis_tab(
            db,
            config,
            labels,
            show_fdv=show_fdv,
            phase_labels=phase_labels,
            tier_labels=tier_labels,
            strategy=strategy,
            reads=reads,
        )
    elif page == "最近新上":
        render_recent_listings_tab(db, tier_labels)
    elif page == "策略榜单":
        render_strategy_boards_tab(db, config, labels, show_fdv=show_fdv, tier_labels=tier_labels)
    elif page == "Watchlist":
        render_watchlist_tab(db, tier_labels)
    elif page == "手动代币":
        render_manual_tokens_tab(
            db, config, labels, show_fdv=show_fdv, tier_labels=tier_labels
        )
    elif page == "采集等级":
        render_tier_management_tab(db, config, tier_labels)
    elif page == "Futures Probability":
        render_futures_probability_tab(
            db, config, labels, show_fdv=show_fdv, tier_labels=tier_labels
        )
    elif page == "AHR999 周期":
        render_ahr999_cycle_tab(db, config)
    elif page == "Alpha 离开原因":
        render_alpha_leave_reasons_tab(db)
    elif page == "现货采集池":
        render_spot_universe_tab(
            db, config, labels, show_fdv=show_fdv, tier_labels=tier_labels
        )


if __name__ == "__main__":
    main()

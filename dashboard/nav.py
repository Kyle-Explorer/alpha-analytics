"""Dashboard page identifiers for sidebar navigation."""

from __future__ import annotations

NAV_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("浏览", ("数据概览", "最近新上", "策略榜单", "Watchlist")),
    ("分析", ("单币分析", "Futures Probability", "AHR999 周期")),
    ("管理", ("手动代币", "采集等级", "现货采集池", "Alpha 离开原因")),
)

NAV_PAGES: tuple[str, ...] = tuple(
    page for _, pages in NAV_GROUPS for page in pages
)

NAV_PAGE_ANALYSIS = "单币分析"
NAV_DEFAULT_PAGE = NAV_PAGE_ANALYSIS
NAV_SESSION_KEY = "nav_page"
NAV_PENDING_KEY = "nav_page_pending"


def apply_pending_navigation(session_state) -> str:
    """Apply deferred page change; return current page."""
    if NAV_SESSION_KEY not in session_state:
        session_state[NAV_SESSION_KEY] = NAV_DEFAULT_PAGE

    pending = session_state.pop(NAV_PENDING_KEY, None)
    if pending is not None and pending in NAV_PAGES:
        session_state[NAV_SESSION_KEY] = pending

    return session_state[NAV_SESSION_KEY]

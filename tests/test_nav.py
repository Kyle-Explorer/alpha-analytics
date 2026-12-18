from __future__ import annotations

from dashboard.nav import (
    NAV_DEFAULT_PAGE,
    NAV_GROUPS,
    NAV_PAGE_ANALYSIS,
    NAV_PAGES,
    NAV_PENDING_KEY,
    NAV_SESSION_KEY,
    apply_pending_navigation,
)


def test_nav_groups_cover_all_pages():
    grouped = [page for _, pages in NAV_GROUPS for page in pages]
    assert grouped == list(NAV_PAGES)
    assert len(NAV_GROUPS) == 3


def test_apply_pending_navigation_defaults_to_analysis():
    state: dict[str, str] = {}
    page = apply_pending_navigation(state)
    assert page == NAV_DEFAULT_PAGE
    assert state[NAV_SESSION_KEY] == NAV_PAGE_ANALYSIS


def test_apply_pending_navigation_sets_page():
    state = {NAV_SESSION_KEY: "数据概览", NAV_PENDING_KEY: NAV_PAGE_ANALYSIS}
    page = apply_pending_navigation(state)
    assert page == NAV_PAGE_ANALYSIS
    assert NAV_PENDING_KEY not in state


def test_apply_pending_navigation_keeps_current_when_no_pending():
    state = {NAV_SESSION_KEY: "Watchlist"}
    page = apply_pending_navigation(state)
    assert page == "Watchlist"

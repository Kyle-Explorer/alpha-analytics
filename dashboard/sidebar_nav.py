"""Grouped ghost-list navigation for the hover flyout sidebar."""

from __future__ import annotations

import streamlit as st

from dashboard.nav import NAV_GROUPS, NAV_PENDING_KEY


def render_sidebar_nav(current_page: str) -> None:
    st.markdown(
        '<div class="aa-nav-brand">Alpha Analytics</div>',
        unsafe_allow_html=True,
    )

    for group_label, pages in NAV_GROUPS:
        st.markdown(
            f'<div class="aa-nav-group-label">{group_label}</div>',
            unsafe_allow_html=True,
        )
        for page_name in pages:
            is_active = page_name == current_page
            if is_active:
                st.markdown(
                    f'<div class="aa-nav-item aa-nav-active">{page_name}</div>',
                    unsafe_allow_html=True,
                )
                continue
            if st.button(
                page_name,
                key=f"nav_{page_name}",
                use_container_width=True,
            ):
                st.session_state[NAV_PENDING_KEY] = page_name
                st.rerun()


def render_sidebar_options() -> bool:
    st.markdown('<div class="aa-nav-spacer"></div>', unsafe_allow_html=True)
    st.markdown('<div class="aa-nav-group-label">显示</div>', unsafe_allow_html=True)
    return st.checkbox("完全稀释市值", value=False, key="show_fdv")

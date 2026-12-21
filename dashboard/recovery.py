"""Read-only fallbacks for transient failures, scoped to one Streamlit session."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

import streamlit as st

from db.backends import transient_turso_error
from db.timezone import now_iso

T = TypeVar("T")


class DashboardReads:
    """One instance per render. Keep only the last complete result per section."""

    def __init__(self, db):
        self.remote = db.uses_turso
        self.scope = hash((db.turso_url, db.turso_auth_token)) if self.remote else None
        self.offline = False
        self._warned = False
        self.revision = None
        self.refresh = False

    @staticmethod
    def invalidate():
        """Drop fast reads after a local edit. Keep the last good offline view."""
        st.session_state.pop("_analysis_fast_reads", None)

    def load(self, section: str, query: Callable[[], T], *, token_id: int | None = None,
             ttl: int = 0, window_days: int | None = None) -> T:
        if not self.remote:
            return query()
        key = "_last_read_" + section
        identity = (self.scope, token_id, window_days)
        cached = st.session_state.get(key)
        if cached and cached[0] != identity:
            cached = None
        # Only reuse a healthy read when the current remote revision is known.
        # Keep the picker and at most three coin histories per browser session.
        fast = st.session_state.setdefault("_analysis_fast_reads", {})
        fast_key = (section, identity)
        if ttl and not self.offline and self.revision is not None:
            hit = fast.get(fast_key)
            if (hit and not self.refresh and hit[0] == self.revision
                    and time.monotonic() < hit[1]):
                st.session_state[key] = hit[2]
                return hit[2][2]
        if not self.offline or not cached:
            try:
                with st.spinner(f"正在读取{section}…"):
                    data = query()
            except ValueError as exc:
                if not transient_turso_error(exc) or not cached:
                    raise
                self.offline = True
            else:
                entry = (identity, now_iso(), data)
                st.session_state[key] = entry
                if ttl and self.revision is not None:
                    fast.pop(fast_key, None)
                    fast[fast_key] = (self.revision, time.monotonic() + ttl, entry)
                    keys = [k for k in fast if k[0] == section]
                    for old in keys[:-(3 if token_id is not None else 1)]:
                        fast.pop(old)
                return data
        self.invalidate()
        if not self._warned:
            st.warning("Turso 连接暂时中断，以下内容为本次会话的只读缓存。请勿当作实时行情。")
            st.button("重新连接", key="retry_cached_reads")
            self._warned = True
        st.caption(f"{section}上次读取时间 {cached[1]}")
        return cached[2]

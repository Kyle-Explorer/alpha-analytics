"""Read-only fallbacks for transient failures, scoped to one Streamlit session."""

from __future__ import annotations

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

    def load(self, section: str, query: Callable[[], T], *, token_id: int | None = None) -> T:
        if not self.remote:
            return query()
        key = "_last_read_" + section
        identity = (self.scope, token_id)
        cached = st.session_state.get(key)
        if cached and cached[0] != identity:
            cached = None
        if not self.offline or not cached:
            try:
                data = query()
            except ValueError as exc:
                if not transient_turso_error(exc) or not cached:
                    raise
                self.offline = True
            else:
                st.session_state[key] = (identity, now_iso(), data)
                return data
        if not self._warned:
            st.warning("Turso 连接暂时中断，以下内容为本次会话的只读缓存。请勿当作实时行情。")
            st.button("重新连接", key="retry_cached_reads")
            self._warned = True
        st.caption(f"{section}上次读取时间 {cached[1]}")
        return cached[2]

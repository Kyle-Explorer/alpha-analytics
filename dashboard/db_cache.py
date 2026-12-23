"""Cached read-only dashboard queries (invalidated on DB file mtime or collector success)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

from collector.alerts import META_SUCCESS
from collector.cloud_cycle import LAST_CAPTURE, LAST_REPAIR, QUALITY
from db.models import Database, get_db, load_config
from scorer.harvest_score import get_harvest_board

CACHE_TTL_LOCAL_SECONDS = 30
CACHE_TTL_REMOTE_SECONDS = 300


def cache_ttl_seconds(db: Database) -> int:
    return CACHE_TTL_REMOTE_SECONDS if db.uses_turso else CACHE_TTL_LOCAL_SECONDS


REVISION_KEYS = (META_SUCCESS, LAST_CAPTURE, LAST_REPAIR, "cloud_analyzed_capture_at")


def dashboard_metadata(conn) -> dict:
    keys = (*REVISION_KEYS, QUALITY, "bootstrap_started_at")
    return dict((row[0], row[1]) for row in conn.execute(
        f"SELECT key, value FROM app_meta WHERE key IN ({','.join('?' * len(keys))})", keys
    ).fetchall())


def metadata_revision(meta: dict) -> tuple:
    return tuple(meta.get(key) for key in REVISION_KEYS)


def db_cache_revision(db: Database) -> int:
    """Revision token for @st.cache_data — changes when data may have updated."""
    if db.uses_turso:
        with db.connect() as conn:
            return hash(metadata_revision(dashboard_metadata(conn)))
    stat = db.db_path.stat()
    return int(stat.st_mtime_ns)


@st.cache_data(ttl=CACHE_TTL_REMOTE_SECONDS, show_spinner=False)
def cached_overview_list(revision: int, db_path: str, *, remote: bool) -> list[dict[str, Any]]:
    del revision
    del remote
    db = get_db(load_config(), dashboard=True)
    with db.connect() as conn:
        return db.get_overview_list(conn)


@st.cache_data(ttl=CACHE_TTL_REMOTE_SECONDS, show_spinner=False)
def cached_token_counts(revision: int, db_path: str, *, remote: bool) -> dict[str, int]:
    del revision
    del remote
    db = get_db(load_config(), dashboard=True)
    with db.connect() as conn:
        return db.get_token_counts(conn)


@st.cache_data(ttl=CACHE_TTL_REMOTE_SECONDS, show_spinner=False)
def cached_harvest_board(
    revision: int,
    db_path: str,
    board_key: str,
    top10_min: float,
    *,
    remote: bool,
) -> list[dict[str, Any]]:
    del revision
    del remote
    db = get_db(load_config(), dashboard=True)
    with db.connect() as conn:
        rows = get_harvest_board(conn, board_key, top10_min)
        return db.enrich_table_rows(conn, rows)


@st.cache_data(ttl=CACHE_TTL_REMOTE_SECONDS, show_spinner=False)
def cached_spot_universe_overview(
    revision: int,
    db_path: str,
    *,
    limit: int = 5000,
    remote: bool,
) -> list[dict[str, Any]]:
    del revision
    del remote
    db = get_db(load_config(), dashboard=True)
    with db.connect() as conn:
        return db.get_spot_universe_overview_list(conn, limit=limit)


@st.cache_data(ttl=CACHE_TTL_REMOTE_SECONDS, show_spinner=False)
def cached_recent_listings(
    revision: int, db_path: str, *, since_iso: str, remote: bool
) -> list[dict[str, Any]]:
    del revision
    del remote
    db = get_db(load_config(), dashboard=True)
    with db.connect() as conn:
        return db.get_recent_listings(conn, since_iso)


def db_path_str(db: Database) -> str:
    if db.uses_turso:
        return f"turso:{db.turso_url}"
    return str(db.db_path.resolve())


def cache_extra_key(db: Database) -> dict[str, Any]:
    return {"remote": db.uses_turso}
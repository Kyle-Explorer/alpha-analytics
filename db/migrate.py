from __future__ import annotations

import sqlite3
from typing import Any

from db.timezone import TIMESTAMP_MIGRATION_META_KEY, migrate_timestamp_to_app_tz, now_iso

TOKEN_MIGRATIONS: dict[str, str] = {
    "source_type": "TEXT NOT NULL DEFAULT 'alpha'",
    "is_stock": "INTEGER DEFAULT 0",
    "is_manual": "INTEGER DEFAULT 0",
    "tier": "INTEGER NOT NULL DEFAULT 1",
    "tier_locked": "INTEGER DEFAULT 0",
    "collect_interval_minutes": "INTEGER",
    "last_collected_at": "TEXT",
    "tier_updated_at": "TEXT",
    "alpha_listed_at": "TEXT",
    "spot_listed_at": "TEXT",
    "futures_listed_at": "TEXT",
    "spot_pair": "TEXT",
    "spot_source_kind": "TEXT",
    "market_cap_rank": "INTEGER",
    "is_spot_only": "INTEGER DEFAULT 0",
    "graduated_spot": "INTEGER DEFAULT 0",
}


SNAPSHOT_MIGRATIONS: dict[str, str] = {
    "fdv": "REAL",
    "circulation_rate": "REAL",
    "funding_rate": "REAL",
    "last_funding_rate": "REAL",
    "funding_interval_hours": "INTEGER",
    "next_funding_time": "TEXT",
    "futures_open_interest": "REAL",
    "futures_ls_account_ratio": "REAL",
    "futures_ls_position_ratio": "REAL",
    "snapshot_source": "TEXT",
    "futures_provenance": "TEXT",
    "kol_pct": "REAL",
    "pro_pct": "REAL",
    "kol_holders": "INTEGER",
    "kyc_holder_count": "INTEGER",
}

TIMESTAMP_COLUMNS: tuple[tuple[str, str], ...] = (
    ("snapshots", "captured_at"),
    ("snapshots", "next_funding_time"),
    ("events", "event_time"),
    ("harvest_scores", "scored_at"),
    ("tokens", "last_collected_at"),
    ("tokens", "tier_updated_at"),
    ("tokens", "alpha_listed_at"),
    ("tokens", "spot_listed_at"),
    ("tokens", "futures_listed_at"),
)


def _get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM app_meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO app_meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def migrate_timestamps_to_app_tz(conn: sqlite3.Connection) -> None:
    if _get_meta(conn, TIMESTAMP_MIGRATION_META_KEY):
        return

    for table, column in TIMESTAMP_COLUMNS:
        rows = conn.execute(
            f"SELECT id, {column} FROM {table} WHERE {column} IS NOT NULL AND {column} != ''"
        ).fetchall()
        for row in rows:
            old_value = row[1]
            new_value = migrate_timestamp_to_app_tz(old_value)
            if new_value and new_value != old_value:
                conn.execute(
                    f"UPDATE {table} SET {column} = ? WHERE id = ?",
                    (new_value, row[0]),
                )

    meta_rows = conn.execute("SELECT key, value FROM app_meta").fetchall()
    for key, value in meta_rows:
        if key == TIMESTAMP_MIGRATION_META_KEY:
            continue
        new_value = migrate_timestamp_to_app_tz(value)
        if new_value and new_value != value:
            _set_meta(conn, key, new_value)

    _set_meta(conn, TIMESTAMP_MIGRATION_META_KEY, now_iso())


def _backfill_alpha_listed_at(conn: sqlite3.Connection) -> None:
    """Copy legacy listing_time (ms) into alpha_listed_at ISO when missing."""
    from datetime import datetime

    from db.timezone import APP_TZ

    rows = conn.execute(
        """
        SELECT id, listing_time FROM tokens
        WHERE listing_time IS NOT NULL
          AND (alpha_listed_at IS NULL OR alpha_listed_at = '')
        """
    ).fetchall()
    for row in rows:
        ms = int(row["listing_time"])
        iso = datetime.fromtimestamp(ms / 1000, tz=APP_TZ).replace(microsecond=0).isoformat()
        conn.execute(
            "UPDATE tokens SET alpha_listed_at = ? WHERE id = ?",
            (iso, row["id"]),
        )


ALPHA_OFFLINE_EVENTS_MIGRATION = "alpha_offline_events_v2"
ALPHA_OFFLINE_EVENTS_MIGRATION_V3 = "alpha_offline_events_v3"


def _cleanup_spurious_alpha_delisted(conn: sqlite3.Connection) -> None:
    if _get_meta(conn, ALPHA_OFFLINE_EVENTS_MIGRATION):
        return
    conn.execute("DELETE FROM events WHERE event_type = 'alpha_delisted'")
    _set_meta(conn, ALPHA_OFFLINE_EVENTS_MIGRATION, now_iso())


def _repair_alpha_offline_events_v3(conn: sqlite3.Connection) -> None:
    if _get_meta(conn, ALPHA_OFFLINE_EVENTS_MIGRATION_V3):
        return
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from collector.alpha_offline import repair_alpha_offline_events

    repair_alpha_offline_events(conn)
    _set_meta(conn, ALPHA_OFFLINE_EVENTS_MIGRATION_V3, now_iso())


def migrate_schema(conn: sqlite3.Connection) -> None:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(tokens)")}
    for column, typedef in TOKEN_MIGRATIONS.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE tokens ADD COLUMN {column} {typedef}")

    snap_cols = {row[1] for row in conn.execute("PRAGMA table_info(snapshots)")}
    for column, typedef in SNAPSHOT_MIGRATIONS.items():
        if column not in snap_cols:
            conn.execute(f"ALTER TABLE snapshots ADD COLUMN {column} {typedef}")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS futures_probability_scores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
            scored_at TEXT NOT NULL,
            probability_score REAL NOT NULL,
            probability_level TEXT NOT NULL,
            features_json TEXT,
            weights_json TEXT,
            weights_version TEXT,
            details_json TEXT,
            score_explain_json TEXT,
            UNIQUE(token_id, scored_at)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_futures_prob_time
        ON futures_probability_scores(scored_at DESC, probability_score DESC)
        """
    )

    fp_cols = {row[1] for row in conn.execute("PRAGMA table_info(futures_probability_scores)")}
    if "weights_version" not in fp_cols:
        conn.execute("ALTER TABLE futures_probability_scores ADD COLUMN weights_version TEXT")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS latest_harvest_scores (
            token_id INTEGER PRIMARY KEY REFERENCES tokens(id) ON DELETE CASCADE,
            scored_at TEXT NOT NULL,
            harvest_score REAL NOT NULL,
            phase TEXT NOT NULL,
            short_risk INTEGER DEFAULT 0,
            details_json TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS latest_futures_probability_scores (
            token_id INTEGER PRIMARY KEY REFERENCES tokens(id) ON DELETE CASCADE,
            scored_at TEXT NOT NULL,
            probability_score REAL NOT NULL,
            probability_level TEXT NOT NULL,
            features_json TEXT,
            weights_version TEXT,
            details_json TEXT,
            score_explain_json TEXT
        )
        """
    )
    if not _get_meta(conn, "latest_score_tables_backfilled_v1"):
        conn.execute(
            """
            INSERT OR REPLACE INTO latest_harvest_scores (
                token_id, scored_at, harvest_score, phase, short_risk, details_json
            )
            SELECT hs.token_id, hs.scored_at, hs.harvest_score, hs.phase, hs.short_risk, hs.details_json
            FROM harvest_scores hs
            JOIN (
                SELECT token_id, MAX(scored_at) AS max_scored_at
                FROM harvest_scores GROUP BY token_id
            ) latest ON latest.token_id = hs.token_id
                    AND latest.max_scored_at = hs.scored_at
            """
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO latest_futures_probability_scores (
                token_id, scored_at, probability_score, probability_level,
                features_json, weights_version, details_json, score_explain_json
            )
            SELECT fps.token_id, fps.scored_at, fps.probability_score, fps.probability_level,
                   fps.features_json, fps.weights_version, fps.details_json, fps.score_explain_json
            FROM futures_probability_scores fps
            JOIN (
                SELECT token_id, MAX(scored_at) AS max_scored_at
                FROM futures_probability_scores GROUP BY token_id
            ) latest ON latest.token_id = fps.token_id
                    AND latest.max_scored_at = fps.scored_at
            """
        )
        _set_meta(conn, "latest_score_tables_backfilled_v1", now_iso())

    # Manual / graduated tokens must stay collectible even if Alpha list marks them offline.
    conn.execute(
        "UPDATE tokens SET offline = 0 WHERE is_manual = 1 AND offline = 1"
    )
    cols = {row[1] for row in conn.execute("PRAGMA table_info(tokens)").fetchall()}
    if "graduated_spot" in cols:
        conn.execute(
            """
            UPDATE tokens SET offline = 0
            WHERE COALESCE(graduated_spot, 0) = 1 AND offline = 1 AND is_manual = 0
            """
        )

    migrate_timestamps_to_app_tz(conn)

    _backfill_alpha_listed_at(conn)

    _cleanup_spurious_alpha_delisted(conn)

    _repair_alpha_offline_events_v3(conn)

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS token_lifecycle_reasons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_id INTEGER NOT NULL UNIQUE REFERENCES tokens(id) ON DELETE CASCADE,
            reason_type TEXT NOT NULL,
            reason_label TEXT NOT NULL,
            confidence TEXT NOT NULL DEFAULT 'medium',
            evidence_source TEXT,
            evidence_url TEXT,
            evidence_title TEXT,
            related_token_id INTEGER REFERENCES tokens(id),
            details_json TEXT,
            resolved_at TEXT NOT NULL,
            resolved_by TEXT NOT NULL DEFAULT 'auto'
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_lifecycle_reason_type
        ON token_lifecycle_reasons(reason_type)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS binance_announcement_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            release_time TEXT,
            url TEXT,
            catalog_name TEXT,
            raw_json TEXT,
            fetched_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_announcement_release
        ON binance_announcement_cache(release_time DESC)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS spot_universe_candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            name TEXT,
            source_kind TEXT NOT NULL,
            market_cap REAL,
            market_cap_rank INTEGER,
            spot_pair TEXT NOT NULL DEFAULT '',
            chain_id TEXT,
            contract_address TEXT,
            token_id INTEGER REFERENCES tokens(id),
            announcement_code TEXT,
            announcement_title TEXT,
            announcement_url TEXT,
            listing_time TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            skip_reason TEXT,
            last_checked_at TEXT,
            next_check_at TEXT,
            details_json TEXT,
            UNIQUE(symbol, source_kind, spot_pair)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_spot_universe_status
        ON spot_universe_candidates(status, source_kind)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_tokens_spot_pair
        ON tokens(spot_pair)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS spot_klines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
            interval TEXT NOT NULL DEFAULT '1h',
            open_time TEXT NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume REAL,
            UNIQUE(token_id, interval, open_time)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_spot_klines_token_time
        ON spot_klines(token_id, open_time ASC)
        """
    )

    if conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='events'"
    ).fetchone():
        conn.execute(
            """
            DELETE FROM events
            WHERE event_type = 'futures_listed'
              AND id IN (
                SELECT e.id FROM events e
                WHERE e.event_type = 'futures_listed'
                  AND EXISTS (
                    SELECT 1 FROM snapshots s
                    WHERE s.token_id = e.token_id
                      AND s.captured_at < e.event_time
                      AND s.has_futures = 1
                  )
              )
            """
        )

    _migrate_note_reminders_tables(conn)

    _migrate_ahr999_tables(conn)

    apply_numbered_migrations(conn)


def _migrate_note_reminders_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS token_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_token_notes_token
        ON token_notes(token_id, created_at DESC)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS note_reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id INTEGER REFERENCES token_notes(id) ON DELETE SET NULL,
            token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
            label TEXT NOT NULL,
            condition_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            trigger_mode TEXT NOT NULL DEFAULT 'recurring',
            cooldown_hours REAL NOT NULL DEFAULT 12,
            last_triggered_at TEXT,
            completed_at TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_note_reminders_active
        ON note_reminders(status, token_id)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS note_reminder_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reminder_id INTEGER NOT NULL REFERENCES note_reminders(id) ON DELETE CASCADE,
            token_id INTEGER NOT NULL REFERENCES tokens(id) ON DELETE CASCADE,
            triggered_at TEXT NOT NULL,
            current_value REAL,
            baseline_value REAL,
            delta_value REAL,
            email_sent INTEGER DEFAULT 0,
            details_json TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_note_reminder_events_reminder
        ON note_reminder_events(reminder_id, triggered_at DESC)
        """
    )


def _migrate_ahr999_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ahr999_daily (
            date TEXT PRIMARY KEY,
            btc_close REAL NOT NULL,
            btc_ma200 REAL,
            btc_gma200 REAL,
            growth_value REAL,
            ahr999 REAL,
            formula_version TEXT NOT NULL DEFAULT 'v1',
            source TEXT NOT NULL DEFAULT 'binance',
            coinglass_ahr999 REAL,
            calibration_delta REAL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ahr999_daily_date
        ON ahr999_daily(date DESC)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ahr999_turning_points (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL UNIQUE,
            date_precision TEXT NOT NULL DEFAULT 'day',
            point_type TEXT NOT NULL,
            is_extreme INTEGER NOT NULL DEFAULT 0,
            ahr999 REAL,
            btc_price REAL,
            btc_price_date TEXT,
            related_btc_price REAL,
            related_btc_date TEXT,
            ahr999_btc_ratio REAL,
            note TEXT,
            source TEXT NOT NULL DEFAULT 'manual_import',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ahr999_turning_points_date
        ON ahr999_turning_points(date DESC)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ahr999_turning_point_candidates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            point_type TEXT NOT NULL,
            ahr999 REAL,
            btc_price REAL,
            score REAL,
            reason_json TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            note TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(date, point_type)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ahr999_candidates_status
        ON ahr999_turning_point_candidates(status, date DESC)
        """
    )


CURRENT_SCHEMA_VERSION = 5


def _ensure_schema_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )


def _get_applied_schema_versions(conn: sqlite3.Connection) -> set[int]:
    _ensure_schema_migrations_table(conn)
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    return {int(row[0]) for row in rows}


def _record_schema_migration(conn: sqlite3.Connection, version: int, description: str) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO schema_migrations (version, description, applied_at)
        VALUES (?, ?, ?)
        """,
        (version, description, now_iso()),
    )


def _migrate_tier_remap_0_to_10(conn: sqlite3.Connection) -> None:
    """Remap legacy tier 5 (archived) to tier 10; schedule first redistribution in 7 days."""
    from datetime import timedelta

    from collector.tier_manager import TIER_REDISTRIBUTION_AT_META
    from db.timezone import now_datetime

    has_tokens = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tokens'"
    ).fetchone()
    if has_tokens:
        conn.execute("UPDATE tokens SET tier = 10 WHERE tier = 5")
    now = now_datetime()
    redistribution_at = (now + timedelta(days=7)).replace(microsecond=0)
    _set_meta(conn, "tier_migration_at", now_iso())
    _set_meta(conn, TIER_REDISTRIBUTION_AT_META, redistribution_at.isoformat())


def _migrate_oi_quantity_to_notional(conn: sqlite3.Connection) -> None:
    """Convert stored OI contracts into USD notional using snapshot price."""
    has_snaps = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'snapshots'"
    ).fetchone()
    if not has_snaps:
        return
    cols = {row[1] for row in conn.execute("PRAGMA table_info(snapshots)").fetchall()}
    if "futures_open_interest" not in cols or "price" not in cols:
        return
    conn.execute(
        """
        UPDATE snapshots
        SET futures_open_interest = futures_open_interest * price
        WHERE futures_open_interest IS NOT NULL
          AND price IS NOT NULL
          AND price > 0
        """
    )


def _migrate_graduated_spot_column(conn: sqlite3.Connection) -> None:
    """Ensure graduated_spot exists (also covered by TOKEN_MIGRATIONS)."""
    has_tokens = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tokens'"
    ).fetchone()
    if not has_tokens:
        return
    cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(tokens)").fetchall()
    }
    if "graduated_spot" not in cols:
        conn.execute(
            "ALTER TABLE tokens ADD COLUMN graduated_spot INTEGER DEFAULT 0"
        )


def _migrate_away_snapshot_runs(conn: sqlite3.Connection) -> None:
    """Persist away-snapshot slot delivery state for retry and audit."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS away_snapshot_runs (
            slot_key TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            expected_count INTEGER NOT NULL DEFAULT 0,
            expected_json TEXT NOT NULL DEFAULT '[]',
            delivered_json TEXT NOT NULL DEFAULT '[]',
            failed_json TEXT NOT NULL DEFAULT '{}',
            attempt_count INTEGER NOT NULL DEFAULT 0,
            attachment_count INTEGER NOT NULL DEFAULT 0,
            attachment_bytes INTEGER NOT NULL DEFAULT 0,
            last_smtp_at TEXT,
            last_message_id TEXT,
            last_error TEXT,
            output_dir TEXT,
            message_ids_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_away_snapshot_runs_status
        ON away_snapshot_runs(status, updated_at)
        """
    )


def apply_numbered_migrations(conn: sqlite3.Connection) -> None:
    """Run versioned schema migrations after legacy idempotent migrate_schema steps."""
    _ensure_schema_migrations_table(conn)
    applied = _get_applied_schema_versions(conn)
    if 1 not in applied:
        _record_schema_migration(conn, 1, "baseline_legacy_migrate_schema")

    pending: list[tuple[int, str, Any]] = [
        (2, "tier_remap_0_to_10", _migrate_tier_remap_0_to_10),
        (3, "tokens_graduated_spot", _migrate_graduated_spot_column),
        (4, "oi_quantity_to_notional", _migrate_oi_quantity_to_notional),
        (5, "away_snapshot_runs", _migrate_away_snapshot_runs),
    ]
    for version, description, fn in pending:
        if version in applied:
            continue
        fn(conn)
        _record_schema_migration(conn, version, description)

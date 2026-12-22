from __future__ import annotations

"""Database access layer.

Token retention policy: rows in ``tokens`` must never be deleted by application
code. Leaving Alpha is modeled with ``offline=1`` (soft hide); historical
snapshots and events are kept for re-list reference.
"""

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

import yaml

from db import enrichment
from db.dashboard_reads import DashboardQueryError, dashboard_read
from db.migrate import migrate_schema
from db.repositories import ahr999 as ahr999_repo
from db.repositories import events as events_repo
from db.repositories import listings as listings_repo
from db.repositories import meta as meta_repo
from db.repositories import notes as notes_repo
from db.repositories import scores as scores_repo
from db.repositories import snapshots as snapshot_repo
from db.repositories import tokens as token_repo
from db.repositories import watchlist as watchlist_repo
from db.backends import (
    collection_cycle,
    is_turso_configured,
    managed_connection,
    prepare_schema_script,
    schema_init_key,
    turso_credentials_from_config,
)
from db.timezone import APP_TZ

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
SPOT_CHAIN_ID = "SPOT"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if (
            key in merged
            and isinstance(merged[key], dict)
            and isinstance(value, dict)
        ):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _env_bool(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return None
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _apply_config_env_overrides(cfg: dict[str, Any]) -> dict[str, Any]:
    turso_url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    turso_token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
    if turso_url:
        cfg.setdefault("database", {})["turso_url"] = turso_url
    if turso_token:
        cfg.setdefault("database", {})["turso_auth_token"] = turso_token

    email = cfg.setdefault("alerts", {}).setdefault("email", {})
    smtp_password = (
        os.environ.get("ALPHA_SMTP_PASSWORD", "").strip()
        or os.environ.get("ALERTS_SMTP_PASSWORD", "").strip()
    )
    if smtp_password:
        email["password"] = smtp_password
    smtp_user = (
        os.environ.get("ALPHA_SMTP_USER", "").strip()
        or os.environ.get("ALERTS_SMTP_USERNAME", "").strip()
    )
    if smtp_user:
        email["username"] = smtp_user
        if not email.get("from_addr"):
            email["from_addr"] = smtp_user
    smtp_host = os.environ.get("ALPHA_SMTP_HOST", "").strip()
    if smtp_host:
        email["smtp_host"] = smtp_host
    smtp_port = os.environ.get("ALPHA_SMTP_PORT", "").strip()
    if smtp_port:
        try:
            email["smtp_port"] = int(smtp_port)
        except ValueError:
            pass
    smtp_to = os.environ.get("ALPHA_SMTP_TO", "").strip()
    if smtp_to:
        email["to_addrs"] = [a.strip() for a in smtp_to.split(",") if a.strip()]

    proxy_enabled = _env_bool("ALPHA_PROXY_ENABLED")
    if proxy_enabled is not None:
        cfg.setdefault("proxy", {})["enabled"] = proxy_enabled
    proxy_http = os.environ.get("ALPHA_PROXY_HTTP", "").strip()
    if proxy_http:
        px = cfg.setdefault("proxy", {})
        px["http"] = proxy_http
        px["https"] = proxy_http
        if proxy_enabled is None:
            px["enabled"] = True

    serverless = _env_bool("ALPHA_SERVERLESS")
    if serverless is not None:
        cfg.setdefault("runtime", {})["serverless"] = serverless

    cycle_timeout = os.environ.get("ALPHA_CYCLE_TIMEOUT_MINUTES", "").strip()
    if cycle_timeout:
        try:
            cfg.setdefault("collector", {})["cycle_timeout_minutes"] = float(cycle_timeout)
        except ValueError:
            pass

    return cfg


def is_serverless_mode(config: dict[str, Any] | None = None) -> bool:
    cfg = config or load_config()
    return bool((cfg.get("runtime") or {}).get("serverless"))


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or ROOT / "config.yaml"
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    local_path = path.parent / "config.local.yaml"
    if local_path.exists():
        with open(local_path, encoding="utf-8") as f:
            local_cfg = yaml.safe_load(f) or {}
        cfg = _deep_merge(cfg, local_cfg)
    return _apply_config_env_overrides(cfg)


def parse_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def parse_bool_int(value: Any) -> int:
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return 1 if value else 0
    if isinstance(value, str):
        return 1 if value.lower() in {"1", "true", "yes"} else 0
    return 0


def listing_ms_to_iso(listing_time_ms: int | None) -> str | None:
    if not listing_time_ms:
        return None
    return datetime.fromtimestamp(int(listing_time_ms) / 1000, tz=APP_TZ).replace(microsecond=0).isoformat()


def onboard_ms_to_iso(onboard_ms: int | None) -> str | None:
    if not onboard_ms:
        return None
    return datetime.fromtimestamp(int(onboard_ms) / 1000, tz=APP_TZ).replace(microsecond=0).isoformat()


class Database:
    """SQLite / Turso wrapper. The ``tokens`` table is append/update-only — never DELETE."""

    _initialized_paths: set[str] = set()

    def __init__(
        self,
        db_path: Path | str,
        *,
        turso_url: str | None = None,
        turso_auth_token: str | None = None,
    ):
        self.db_path = Path(db_path)
        self.turso_url = (turso_url or "").strip() or None
        self.turso_auth_token = (turso_auth_token or "").strip() or None
        if not is_turso_configured(self.turso_url, self.turso_auth_token):
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def uses_turso(self) -> bool:
        return is_turso_configured(self.turso_url, self.turso_auth_token)

    @contextmanager
    def collection_cycle(self) -> Iterator[None]:
        with collection_cycle():
            yield

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with managed_connection(
            db_path=self.db_path,
            turso_url=self.turso_url,
            turso_auth_token=self.turso_auth_token,
        ) as conn:
            yield conn  # type: ignore[misc]

    def init_schema(self, *, dashboard: bool = False) -> None:
        key = schema_init_key(self.db_path, self.turso_url, self.turso_auth_token)
        if key in Database._initialized_paths:
            return
        sql = SCHEMA_PATH.read_text(encoding="utf-8")
        remote = self.uses_turso
        sql = prepare_schema_script(sql, is_remote=remote)
        stamp = None
        if remote and dashboard:
            # Only skip a previously completed dashboard bootstrap, and only
            # while both the migration sources and the remote DDL are unchanged.
            stamp = hashlib.sha256(
                sql.encode() + Path(__file__).with_name("migrate.py").read_bytes()
            ).hexdigest()
            with dashboard_read(self) as conn:
                try:
                    ready = conn.execute(
                        "SELECT 1 FROM app_meta, pragma_schema_version "
                        "WHERE key = 'dashboard_schema_stamp' AND value = ? || ':' || schema_version",
                        (stamp,),
                    ).fetchone()
                except (ValueError, DashboardQueryError) as exc:
                    message = str(exc).lower()
                    if "no such table: pragma_schema_version" in message:
                        stamp = None
                    elif "no such table: app_meta" not in message:
                        raise
                    ready = None
            if ready:
                Database._initialized_paths.add(key)
                return
        with self.connect() as conn:
            if remote:
                conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(sql)
            migrate_schema(conn)
            if stamp:
                conn.execute(
                    "INSERT OR REPLACE INTO app_meta(key, value) "
                    "SELECT 'dashboard_schema_stamp', ? || ':' || schema_version FROM pragma_schema_version",
                    (stamp,),
                )
        Database._initialized_paths.add(key)

    def get_json_meta(self, conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
        return meta_repo.get_json_meta(conn, key)

    def set_json_meta(self, conn: sqlite3.Connection, key: str, value: dict[str, Any]) -> None:
        meta_repo.set_json_meta(conn, key, value)

    def cleanup_spurious_futures_listed_events(self, conn: sqlite3.Connection) -> int:
        return meta_repo.cleanup_spurious_futures_listed_events(conn)

    def get_meta(self, conn: sqlite3.Connection, key: str) -> str | None:
        return meta_repo.get_meta(conn, key)

    def set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        meta_repo.set_meta(conn, key, value)

    def ensure_bootstrap_started(self, conn: sqlite3.Connection) -> str:
        return meta_repo.ensure_bootstrap_started(conn)

    def set_listing_date_if_empty(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        field: str,
        iso_ts: str | None,
    ) -> None:
        meta_repo.set_listing_date_if_empty(conn, token_id, field, iso_ts)

    def backfill_listing_dates_from_snapshots(self, conn: sqlite3.Connection) -> None:
        meta_repo.backfill_listing_dates_from_snapshots(conn)

    def upsert_token(self, conn: sqlite3.Connection, token: dict[str, Any]) -> int:
        return token_repo.upsert_token(conn, token)

    def get_token_by_spot_pair(self, conn: sqlite3.Connection, spot_pair: str):
        return token_repo.get_token_by_spot_pair(conn, spot_pair)

    def tag_spot_universe_metadata(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        *,
        spot_pair: str | None = None,
        spot_source_kind: str | None = None,
        market_cap_rank: int | None = None,
        spot_listed_at: str | None = None,
    ) -> None:
        token_repo.tag_spot_universe_metadata(
            conn,
            token_id,
            spot_pair=spot_pair,
            spot_source_kind=spot_source_kind,
            market_cap_rank=market_cap_rank,
            spot_listed_at=spot_listed_at,
        )

    def upsert_spot_klines(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        klines: list[list[Any]],
        *,
        interval: str = "1h",
    ) -> int:
        return token_repo.upsert_spot_klines(conn, token_id, klines, interval=interval)

    def get_token_by_contract(
        self, conn: sqlite3.Connection, chain_id: str, contract_address: str
    ):
        return token_repo.get_token_by_contract(
            conn, chain_id=chain_id, contract_address=contract_address
        )

    def add_custom_token(
        self,
        conn: sqlite3.Connection,
        symbol: str,
        chain_id: str,
        contract_address: str,
        name: str | None = None,
        tier: int = 1,
        tier_locked: bool = False,
        collect_interval_minutes: int | None = None,
    ) -> tuple[int, bool]:
        return token_repo.add_custom_token(
            conn,
            symbol,
            chain_id,
            contract_address,
            name=name,
            tier=tier,
            tier_locked=tier_locked,
            collect_interval_minutes=collect_interval_minutes,
        )

    def set_token_tier(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        tier: int,
        locked: bool = True,
        collect_interval_minutes: int | None = None,
    ) -> None:
        token_repo.set_token_tier(
            conn,
            token_id,
            tier,
            locked=locked,
            collect_interval_minutes=collect_interval_minutes,
        )

    def set_collect_interval_minutes(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        minutes: int,
    ) -> None:
        token_repo.set_collect_interval_minutes(conn, token_id, minutes)

    def mark_token_collected(self, conn: sqlite3.Connection, token_id: int, captured_at: str) -> None:
        token_repo.mark_token_collected(conn, token_id, captured_at)

    def insert_snapshot(self, conn: sqlite3.Connection, snapshot: dict[str, Any]) -> None:
        snapshot_repo.insert_snapshot(conn, snapshot)

    def get_token_by_id(self, conn: sqlite3.Connection, token_id: int):
        return token_repo.get_token_by_id(conn, token_id)

    def insert_event(self, conn: sqlite3.Connection, event: dict[str, Any]) -> None:
        events_repo.insert_event(conn, event)

    def event_exists_recent(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        event_type: str,
        hours: int = 24,
    ) -> bool:
        return events_repo.event_exists_recent(conn, token_id, event_type, hours=hours)

    def get_tokens(
        self,
        conn: sqlite3.Connection,
        watchlist_only: bool = False,
        symbols: list[str] | None = None,
        include_offline: bool = False,
        include_stock: bool = False,
        hide_zombie_archived: bool = True,
    ) -> list[sqlite3.Row]:
        return token_repo.get_tokens(
            conn,
            watchlist_only=watchlist_only,
            symbols=symbols,
            include_offline=include_offline,
            include_stock=include_stock,
            hide_zombie_archived=hide_zombie_archived,
        )

    def get_analysis_tokens(self, conn):
        return token_repo.get_analysis_tokens(conn)

    def get_token_counts(self, conn: sqlite3.Connection) -> dict[str, int]:
        return token_repo.get_token_counts(conn)

    def get_delisted_tokens(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return token_repo.get_delisted_tokens(conn)

    def get_offline_alpha_with_reasons(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return token_repo.get_offline_alpha_with_reasons(conn)

    def get_lifecycle_reason(self, conn: sqlite3.Connection, token_id: int) -> dict[str, Any] | None:
        return token_repo.get_lifecycle_reason(conn, token_id)

    def get_spot_universe_candidates(
        self, conn: sqlite3.Connection, *, status: str | None = None, limit: int = 500
    ) -> list[dict[str, Any]]:
        return listings_repo.get_spot_universe_candidates(conn, status=status, limit=limit)

    def get_spot_universe_overview_list(
        self, conn: sqlite3.Connection, *, limit: int = 5000
    ) -> list[dict[str, Any]]:
        return listings_repo.get_spot_universe_overview_list(
            conn,
            limit=limit,
            get_previous_funding_fields=snapshot_repo.get_previous_funding_fields,
        )

    def get_recent_listings(
        self, conn: sqlite3.Connection, since_iso: str
    ) -> list[dict[str, Any]]:
        return listings_repo.list_recent_listings(conn, since_iso)

    def get_collectible_tokens(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return token_repo.get_collectible_tokens(conn)

    def get_latest_snapshots(
        self, conn: sqlite3.Connection, min_top10: float | None = None
    ) -> list[sqlite3.Row]:
        return listings_repo.get_latest_snapshots(conn, min_top10=min_top10)

    def compute_top10_change_24h(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        latest_captured_at: str,
        latest_top10: float | None,
    ) -> float | None:
        return snapshot_repo.compute_top10_change_24h(
            conn, token_id, latest_captured_at, latest_top10
        )

    def _batch_top10_change_24h_map(
        self, conn: sqlite3.Connection, items: list[dict[str, Any]]
    ) -> dict[int, float | None]:
        return enrichment.batch_top10_change_24h_map(conn, items)

    def _batch_previous_funding_fields_map(
        self, conn: sqlite3.Connection, token_ids: list[int]
    ) -> dict[int, dict[str, Any]]:
        return enrichment.batch_previous_funding_fields_map(conn, token_ids)

    def _coalesce_funding_display(
        self,
        conn: sqlite3.Connection,
        item: dict[str, Any],
        *,
        prev: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if item.get("has_futures") != 1:
            return item
        if prev is None:
            prev = self.get_previous_funding_fields(conn, item["token_id"])
        return enrichment.coalesce_funding_display(item, prev)

    def _enrich_table_rows_bulk(
        self, conn: sqlite3.Connection, rows: list
    ) -> list[dict[str, Any]]:
        return enrichment.enrich_table_rows_bulk(
            conn,
            rows,
            get_previous_funding_fields=self.get_previous_funding_fields,
        )

    def get_overview_list(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return listings_repo.get_overview_list(
            conn,
            get_previous_funding_fields=snapshot_repo.get_previous_funding_fields,
        )

    def enrich_table_rows(self, conn: sqlite3.Connection, rows: list) -> list[dict[str, Any]]:
        return self._enrich_table_rows_bulk(conn, rows)

    def get_previous_funding_fields(
        self, conn: sqlite3.Connection, token_id: int
    ) -> dict[str, Any]:
        return snapshot_repo.get_previous_funding_fields(conn, token_id)

    def get_futures_metric_history(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        *,
        since_days: int | None = None,
        limit: int = 500,
        chart_days: int | None = None,
    ) -> list[dict[str, Any]]:
        return snapshot_repo.get_futures_metric_history(
            conn, token_id, since_days=since_days, limit=limit, chart_days=chart_days
        )


    def get_latest_snapshot_for_token(
        self,
        conn: sqlite3.Connection,
        token_id: int,
    ) -> dict[str, Any] | None:
        return snapshot_repo.get_latest_snapshot_for_token(conn, token_id)

    def get_snapshot_history(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        limit: int = 500,
        since_days: int | None = None,
        *,
        token=None,
        chart_days: int | None = None,
    ) -> list[sqlite3.Row]:
        return snapshot_repo.get_snapshot_history(
            conn, token_id, limit=limit, since_days=since_days, token=token, chart_days=chart_days
        )

    def get_events_for_token(
        self, conn: sqlite3.Connection, token_id: int, limit: int = 100
    ) -> list[sqlite3.Row]:
        return events_repo.get_events_for_token(conn, token_id, limit=limit)

    def insert_note(self, conn: sqlite3.Connection, token_id: int, body: str) -> int:
        return notes_repo.insert_note(conn, token_id, body)

    def get_notes_for_token(
        self, conn: sqlite3.Connection, token_id: int, *, limit: int = 50, include_archived: bool = False
    ) -> list[dict[str, Any]]:
        return notes_repo.get_notes_for_token(
            conn, token_id, limit=limit, include_archived=include_archived
        )

    def archive_note(self, conn: sqlite3.Connection, note_id: int) -> None:
        notes_repo.archive_note(conn, note_id)

    def unarchive_note(self, conn: sqlite3.Connection, note_id: int) -> None:
        notes_repo.unarchive_note(conn, note_id)

    def insert_reminder(
        self,
        conn: sqlite3.Connection,
        *,
        token_id: int,
        label: str,
        condition: dict[str, Any],
        note_id: int | None = None,
        status: str = notes_repo.REMINDER_STATUS_DRAFT,
        trigger_mode: str = notes_repo.TRIGGER_MODE_RECURRING,
        cooldown_hours: float = 12.0,
    ) -> int:
        return notes_repo.insert_reminder(
            conn,
            token_id=token_id,
            label=label,
            condition=condition,
            note_id=note_id,
            status=status,
            trigger_mode=trigger_mode,
            cooldown_hours=cooldown_hours,
        )

    def update_reminder(
        self,
        conn: sqlite3.Connection,
        reminder_id: int,
        *,
        label: str | None = None,
        condition: dict[str, Any] | None = None,
        status: str | None = None,
        trigger_mode: str | None = None,
        cooldown_hours: float | None = None,
    ) -> None:
        notes_repo.update_reminder(
            conn,
            reminder_id,
            label=label,
            condition=condition,
            status=status,
            trigger_mode=trigger_mode,
            cooldown_hours=cooldown_hours,
        )

    def delete_reminder(self, conn: sqlite3.Connection, reminder_id: int) -> None:
        notes_repo.delete_reminder(conn, reminder_id)

    def get_reminders_for_token(
        self,
        conn: sqlite3.Connection,
        token_id: int,
        *,
        include_completed: bool = False,
    ) -> list[dict[str, Any]]:
        return notes_repo.get_reminders_for_token(
            conn, token_id, include_completed=include_completed
        )

    def get_active_reminders(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return notes_repo.get_active_reminders(conn)

    def upsert_ahr999_daily(self, conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        ahr999_repo.upsert_daily(conn, row)

    def get_ahr999_daily_series(
        self, conn: sqlite3.Connection, *, since_date: str | None = None, limit: int | None = None
    ) -> list[dict[str, Any]]:
        return ahr999_repo.get_daily_series(conn, since_date=since_date, limit=limit)

    def get_latest_ahr999_daily(self, conn: sqlite3.Connection) -> dict[str, Any] | None:
        return ahr999_repo.get_latest_daily(conn)

    def get_ahr999_turning_points(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return ahr999_repo.get_turning_points(conn)

    def get_ahr999_candidates(
        self, conn: sqlite3.Connection, *, status: str | None = ahr999_repo.CANDIDATE_PENDING
    ) -> list[dict[str, Any]]:
        return ahr999_repo.get_candidates(conn, status=status)

    def confirm_ahr999_candidate(
        self, conn: sqlite3.Connection, candidate_id: int, *, note: str = ""
    ) -> None:
        cand = ahr999_repo.get_candidate_by_id(conn, candidate_id)
        if not cand:
            return
        is_extreme = bool((cand.get("reason") or {}).get("extreme"))
        ahr999_repo.insert_turning_point(
            conn,
            {
                "date": cand["date"],
                "point_type": cand["point_type"],
                "is_extreme": is_extreme,
                "ahr999": cand.get("ahr999"),
                "btc_price": cand.get("btc_price"),
                "btc_price_date": cand["date"],
                "note": note or cand.get("note") or "",
                "source": ahr999_repo.SOURCE_AUTO_CONFIRMED,
            },
        )
        ahr999_repo.set_candidate_status(
            conn, candidate_id, ahr999_repo.CANDIDATE_CONFIRMED, note=note
        )

    def reject_ahr999_candidate(
        self, conn: sqlite3.Connection, candidate_id: int, *, note: str = ""
    ) -> None:
        ahr999_repo.set_candidate_status(
            conn, candidate_id, ahr999_repo.CANDIDATE_REJECTED, note=note
        )


    def add_to_watchlist(self, conn: sqlite3.Connection, token_id: int) -> None:
        watchlist_repo.add_to_watchlist(conn, token_id)

    def remove_from_watchlist(self, conn: sqlite3.Connection, token_id: int) -> None:
        watchlist_repo.remove_from_watchlist(conn, token_id)

    def get_watchlist(self, conn: sqlite3.Connection) -> list[sqlite3.Row]:
        return watchlist_repo.get_watchlist(conn)

    def get_watchlist_cohort_board(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        return watchlist_repo.get_watchlist_cohort_board(conn)

    def upsert_harvest_score(self, conn: sqlite3.Connection, score: dict[str, Any]) -> None:
        scores_repo.upsert_harvest_score(conn, score)

    def upsert_futures_probability_score(self, conn: sqlite3.Connection, score: dict[str, Any]) -> None:
        scores_repo.upsert_futures_probability_score(conn, score)

    def get_latest_futures_probability_scores(
        self, conn: sqlite3.Connection, *, limit: int = 500
    ) -> list[dict[str, Any]]:
        return scores_repo.get_latest_futures_probability_scores(conn, limit=limit)

    def get_futures_probability_history(
        self, conn: sqlite3.Connection, token_id: int, limit: int = 50
    ) -> list[sqlite3.Row]:
        return scores_repo.get_futures_probability_history(conn, token_id, limit=limit)


def get_db(config: dict[str, Any] | None = None, *, dashboard: bool = False) -> Database:
    cfg = config or load_config()
    db_path = ROOT / cfg["database"]["path"]
    turso_url, turso_token = turso_credentials_from_config(cfg)
    if (is_serverless_mode(cfg) or turso_url or turso_token) and not (turso_url and turso_token):
        raise RuntimeError("Both TURSO_DATABASE_URL and TURSO_AUTH_TOKEN are required")
    db = Database(db_path, turso_url=turso_url, turso_auth_token=turso_token)
    db.init_schema(dashboard=dashboard)
    return db

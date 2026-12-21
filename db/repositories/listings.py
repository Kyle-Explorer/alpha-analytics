from __future__ import annotations

import sqlite3
from typing import Any, Callable

from db import enrichment


def get_spot_universe_candidates(
    conn: sqlite3.Connection, *, status: str | None = None, limit: int = 500
) -> list[dict[str, Any]]:
    query = """
        SELECT c.*, t.symbol AS linked_symbol
        FROM spot_universe_candidates c
        LEFT JOIN tokens t ON t.id = c.token_id
        WHERE 1=1
    """
    params: list[Any] = []
    if status:
        query += " AND c.status = ?"
        params.append(status)
    query += " ORDER BY c.market_cap_rank IS NULL, c.market_cap_rank ASC, c.symbol LIMIT ?"
    params.append(limit)
    return [dict(r) for r in conn.execute(query, params).fetchall()]


def get_spot_universe_overview_list(
    conn: sqlite3.Connection,
    *,
    limit: int = 5000,
    get_previous_funding_fields: Callable[[sqlite3.Connection, int], dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            c.id AS candidate_id,
            c.symbol,
            COALESCE(c.name, t.name) AS name,
            c.source_kind AS spot_source_kind,
            c.market_cap,
            c.market_cap_rank,
            c.spot_pair,
            c.status AS candidate_status,
            c.skip_reason,
            c.announcement_title,
            c.listing_time,
            c.token_id,
            t.alpha_id,
            t.chain_id,
            t.contract_address,
            t.source_type,
            t.is_manual,
            t.is_spot_only,
            t.tier,
            t.tier_locked,
            t.collect_interval_minutes,
            t.last_collected_at,
            t.alpha_listed_at,
            t.spot_listed_at,
            t.futures_listed_at,
            s.captured_at,
            s.price,
            s.holders,
            s.top10_pct,
            s.dev_pct,
            s.smart_money_pct,
            s.kol_pct,
            s.pro_pct,
            s.kol_holders,
            s.kyc_holder_count,
            s.liquidity,
            s.volume_24h,
            s.market_cap AS snapshot_market_cap,
            s.fdv,
            s.circulation_rate,
            s.percent_change_24h,
            s.mul_point,
            s.listing_cex,
            s.online_tge,
            s.online_airdrop,
            s.has_futures,
            s.funding_rate,
            s.last_funding_rate,
            s.funding_interval_hours,
            s.futures_open_interest,
            s.futures_ls_account_ratio,
            s.futures_ls_position_ratio,
            hs.harvest_score,
            hs.phase,
            hs.short_risk,
            hs.scored_at,
            CASE WHEN w.token_id IS NOT NULL THEN 1 ELSE 0 END AS on_watchlist
        FROM spot_universe_candidates c
        LEFT JOIN tokens t ON t.id = c.token_id
        LEFT JOIN (
            SELECT s1.*
            FROM snapshots s1
            INNER JOIN (
                SELECT token_id, MAX(captured_at) AS max_captured_at
                FROM snapshots
                GROUP BY token_id
            ) latest ON latest.token_id = s1.token_id
                    AND latest.max_captured_at = s1.captured_at
        ) s ON s.token_id = c.token_id
        LEFT JOIN (
            SELECT hs1.token_id, hs1.harvest_score, hs1.phase, hs1.short_risk, hs1.scored_at
            FROM harvest_scores hs1
            INNER JOIN (
                SELECT token_id, MAX(scored_at) AS max_scored_at
                FROM harvest_scores
                GROUP BY token_id
            ) hx ON hx.token_id = hs1.token_id AND hx.max_scored_at = hs1.scored_at
        ) hs ON hs.token_id = c.token_id
            AND (s.has_futures = 0 OR (s.has_futures = 1 AND s.funding_rate IS NOT NULL))
        LEFT JOIN watchlist w ON w.token_id = c.token_id
        WHERE COALESCE(c.status, '') != 'skipped'
          AND (t.id IS NULL OR COALESCE(t.tier, 0) < 10)
        ORDER BY c.market_cap_rank IS NULL, c.market_cap_rank ASC, c.symbol, c.spot_pair
        LIMIT ?
        """,
        (limit,),
    ).fetchall()

    normalized: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if item.get("snapshot_market_cap") is not None and item.get("market_cap") is None:
            item["market_cap"] = item["snapshot_market_cap"]
        item.pop("snapshot_market_cap", None)
        normalized.append(item)

    return enrichment.enrich_table_rows_bulk(
        conn,
        normalized,
        get_previous_funding_fields=get_previous_funding_fields,
    )


def get_latest_snapshots(
    conn: sqlite3.Connection, min_top10: float | None = None
) -> list[sqlite3.Row]:
    query = """
        SELECT s.*, t.alpha_id, t.symbol, t.name, t.chain_id, t.contract_address,
               t.source_type, t.is_manual, t.tier, t.tier_locked, t.last_collected_at
        FROM snapshots s
        JOIN tokens t ON t.id = s.token_id
        JOIN (
            SELECT token_id, MAX(captured_at) AS max_captured_at
            FROM snapshots GROUP BY token_id
        ) latest ON latest.token_id = s.token_id
                AND latest.max_captured_at = s.captured_at
        WHERE t.is_stock = 0 AND (t.offline = 0 OR t.is_manual = 1)
    """
    params: list[Any] = []
    if min_top10 is not None:
        query += " AND s.top10_pct >= ?"
        params.append(min_top10)
    query += " ORDER BY s.top10_pct IS NULL, s.top10_pct DESC, t.symbol"
    return conn.execute(query, params).fetchall()


def get_overview_list(
    conn: sqlite3.Connection,
    get_previous_funding_fields: Callable[[sqlite3.Connection, int], dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT s.*, t.alpha_id, t.symbol, t.name, t.chain_id, t.contract_address,
               t.source_type, t.is_manual, t.tier, t.tier_locked, t.collect_interval_minutes,
               t.last_collected_at, t.alpha_listed_at, t.spot_listed_at, t.futures_listed_at,
               hs.harvest_score, hs.phase, hs.short_risk, hs.scored_at,
               CASE WHEN w.token_id IS NOT NULL THEN 1 ELSE 0 END AS on_watchlist
        FROM snapshots s
        JOIN tokens t ON t.id = s.token_id
        JOIN (
            SELECT token_id, MAX(captured_at) AS max_captured_at
            FROM snapshots GROUP BY token_id
        ) latest ON latest.token_id = s.token_id
                AND latest.max_captured_at = s.captured_at
        LEFT JOIN (
            SELECT hs1.token_id, hs1.harvest_score, hs1.phase, hs1.short_risk, hs1.scored_at
            FROM harvest_scores hs1
            JOIN (
                SELECT token_id, MAX(scored_at) AS max_scored_at
                FROM harvest_scores GROUP BY token_id
            ) hx ON hx.token_id = hs1.token_id AND hx.max_scored_at = hs1.scored_at
        ) hs ON hs.token_id = s.token_id
            AND (s.has_futures = 0 OR (s.has_futures = 1 AND s.funding_rate IS NOT NULL))
        LEFT JOIN watchlist w ON w.token_id = s.token_id
        WHERE t.is_stock = 0 AND (t.offline = 0 OR t.is_manual = 1)
        ORDER BY s.top10_pct IS NULL, s.top10_pct DESC, t.symbol
        """
    ).fetchall()

    return enrichment.enrich_table_rows_bulk(
        conn,
        rows,
        get_previous_funding_fields=get_previous_funding_fields,
    )


def list_recent_listings(conn: sqlite3.Connection, since_iso: str) -> list[dict[str, Any]]:
    """Unified recent listings feed for dashboard (Alpha / spot / futures)."""
    snapshot_join = """
        LEFT JOIN (
            SELECT s1.token_id, s1.price, s1.market_cap
            FROM snapshots s1
            INNER JOIN (
                SELECT token_id, MAX(captured_at) AS max_captured_at
                FROM snapshots GROUP BY token_id
            ) latest ON latest.token_id = s1.token_id
                    AND latest.max_captured_at = s1.captured_at
        ) s ON s.token_id = t.id
    """
    rows: list[dict[str, Any]] = []

    alpha_rows = conn.execute(
        f"""
        SELECT t.id AS token_id, t.symbol, t.name, '新 Alpha' AS listing_type,
               t.alpha_listed_at AS listed_at, t.tier, COALESCE(t.tier_locked, 0) AS tier_locked,
               s.price, s.market_cap
        FROM tokens t
        {snapshot_join}
        WHERE t.is_stock = 0 AND t.source_type = 'alpha'
          AND t.alpha_listed_at IS NOT NULL AND t.alpha_listed_at >= ?
        """,
        (since_iso,),
    ).fetchall()
    rows.extend(dict(r) for r in alpha_rows)

    spot_rows = conn.execute(
        f"""
        SELECT t.id AS token_id, t.symbol, t.name, '新上现货' AS listing_type,
               t.spot_listed_at AS listed_at, t.tier, COALESCE(t.tier_locked, 0) AS tier_locked,
               s.price, s.market_cap
        FROM tokens t
        {snapshot_join}
        WHERE t.is_stock = 0 AND t.spot_listed_at IS NOT NULL AND t.spot_listed_at >= ?
        """,
        (since_iso,),
    ).fetchall()
    rows.extend(dict(r) for r in spot_rows)

    futures_rows = conn.execute(
        f"""
        SELECT t.id AS token_id, t.symbol, t.name, '上合约' AS listing_type,
               t.futures_listed_at AS listed_at, t.tier, COALESCE(t.tier_locked, 0) AS tier_locked,
               s.price, s.market_cap
        FROM tokens t
        {snapshot_join}
        WHERE t.is_stock = 0 AND t.futures_listed_at IS NOT NULL AND t.futures_listed_at >= ?
        """,
        (since_iso,),
    ).fetchall()
    rows.extend(dict(r) for r in futures_rows)

    event_rows = conn.execute(
        f"""
        SELECT t.id AS token_id, t.symbol, t.name,
               CASE e.event_type
                   WHEN 'spot_listed' THEN '新上现货'
                   WHEN 'futures_listed' THEN '上合约'
                   ELSE e.event_type
               END AS listing_type,
               e.event_time AS listed_at, t.tier, COALESCE(t.tier_locked, 0) AS tier_locked,
               s.price, s.market_cap
        FROM events e
        JOIN tokens t ON t.id = e.token_id
        {snapshot_join}
        WHERE t.is_stock = 0
          AND e.event_type IN ('spot_listed', 'futures_listed')
          AND e.event_time >= ?
        """,
        (since_iso,),
    ).fetchall()
    rows.extend(dict(r) for r in event_rows)

    deduped: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        token_id = int(row["token_id"])
        listing_type = str(row["listing_type"])
        key = (token_id, listing_type)
        existing = deduped.get(key)
        if existing is None or str(row.get("listed_at") or "") > str(existing.get("listed_at") or ""):
            deduped[key] = row

    result = list(deduped.values())
    result.sort(key=lambda r: str(r.get("listed_at") or ""), reverse=True)
    return result

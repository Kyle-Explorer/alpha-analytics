from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from db.timezone import cutoff_iso, parse_ts

SNAPSHOT_SOURCE_LIVE = "live"
SNAPSHOT_SOURCE_KLINE = "kline_backfill"

def get_latest_snapshot_for_token(
    conn: sqlite3.Connection,
    token_id: int,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT * FROM snapshots
        WHERE token_id = ?
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    return dict(row) if row else None


def get_previous_funding_fields(conn: sqlite3.Connection, token_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT funding_rate, last_funding_rate, funding_interval_hours, next_funding_time,
               futures_open_interest, futures_ls_account_ratio, futures_ls_position_ratio
        FROM snapshots
        WHERE token_id = ?
          AND (
                funding_rate IS NOT NULL
             OR last_funding_rate IS NOT NULL
             OR funding_interval_hours IS NOT NULL
             OR futures_open_interest IS NOT NULL
             OR futures_ls_account_ratio IS NOT NULL
             OR futures_ls_position_ratio IS NOT NULL
          )
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    return dict(row) if row else {}


def compute_top10_change_24h(
    conn: sqlite3.Connection,
    token_id: int,
    latest_captured_at: str,
    latest_top10: float | None,
) -> float | None:
    if latest_top10 is None or not latest_captured_at:
        return None
    dt = parse_ts(latest_captured_at)
    if dt is None:
        return None
    cutoff = (dt - timedelta(hours=24)).replace(microsecond=0).isoformat()
    baseline = conn.execute(
        """
        SELECT top10_pct FROM snapshots
        WHERE token_id = ? AND captured_at <= ? AND top10_pct IS NOT NULL
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (token_id, cutoff),
    ).fetchone()
    if baseline is None:
        return None
    return round(latest_top10 - float(baseline["top10_pct"]), 4)


def insert_snapshot(conn: sqlite3.Connection, snapshot: dict[str, Any]) -> None:
    source = snapshot.get("snapshot_source") or SNAPSHOT_SOURCE_LIVE
    conn.execute(
        """
        INSERT OR REPLACE INTO snapshots (
            token_id, captured_at, price, holders, top10_pct, dev_pct,
            smart_money_pct, kol_pct, pro_pct, kol_holders, kyc_holder_count,
            liquidity, volume_24h, market_cap, fdv,
            circulation_rate, percent_change_24h, mul_point, listing_cex,
            online_tge, online_airdrop, has_futures, funding_rate,
            last_funding_rate, funding_interval_hours, next_funding_time,
            futures_open_interest, futures_ls_account_ratio, futures_ls_position_ratio,
            snapshot_source, futures_provenance
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snapshot["token_id"],
            snapshot["captured_at"],
            snapshot.get("price"),
            snapshot.get("holders"),
            snapshot.get("top10_pct"),
            snapshot.get("dev_pct"),
            snapshot.get("smart_money_pct"),
            snapshot.get("kol_pct"),
            snapshot.get("pro_pct"),
            snapshot.get("kol_holders"),
            snapshot.get("kyc_holder_count"),
            snapshot.get("liquidity"),
            snapshot.get("volume_24h"),
            snapshot.get("market_cap"),
            snapshot.get("fdv"),
            snapshot.get("circulation_rate"),
            snapshot.get("percent_change_24h"),
            snapshot.get("mul_point"),
            snapshot.get("listing_cex", 0),
            snapshot.get("online_tge", 0),
            snapshot.get("online_airdrop", 0),
            snapshot.get("has_futures", 0),
            snapshot.get("funding_rate"),
            snapshot.get("last_funding_rate"),
            snapshot.get("funding_interval_hours"),
            snapshot.get("next_funding_time"),
            snapshot.get("futures_open_interest"),
            snapshot.get("futures_ls_account_ratio"),
            snapshot.get("futures_ls_position_ratio"),
            source,
            snapshot.get("futures_provenance"),
        ),
    )


def insert_backfill_snapshot_ignore(conn: sqlite3.Connection, snapshot: dict[str, Any]) -> bool:
    """Insert kline backfill row; never overwrite an existing snapshot."""
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO snapshots (
            token_id, captured_at, price, volume_24h, has_futures,
            last_funding_rate, funding_interval_hours, snapshot_source
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snapshot["token_id"],
            snapshot["captured_at"],
            snapshot.get("price"),
            snapshot.get("volume_24h"),
            snapshot.get("has_futures", 0),
            snapshot.get("last_funding_rate"),
            snapshot.get("funding_interval_hours"),
            SNAPSHOT_SOURCE_KLINE,
        ),
    )
    return int(cur.rowcount or 0) > 0


def merge_backfill_funding(
    conn: sqlite3.Connection,
    token_id: int,
    captured_at: str,
    *,
    last_funding_rate: float,
    funding_interval_hours: int,
) -> bool:
    """Fill funding on an existing backfill row, or insert a funding-only backfill row."""
    row = conn.execute(
        """
        SELECT id, snapshot_source, funding_rate FROM snapshots
        WHERE token_id = ? AND captured_at = ?
        """,
        (token_id, captured_at),
    ).fetchone()
    if row is None:
        return insert_backfill_snapshot_ignore(
            conn,
            {
                "token_id": token_id,
                "captured_at": captured_at,
                "has_futures": 1,
                "last_funding_rate": last_funding_rate,
                "funding_interval_hours": funding_interval_hours,
            },
        )
    source = row["snapshot_source"]
    if source not in (None, "", SNAPSHOT_SOURCE_KLINE):
        return False
    conn.execute(
        """
        UPDATE snapshots SET
            has_futures = 1,
            last_funding_rate = ?,
            funding_interval_hours = ?,
            snapshot_source = COALESCE(snapshot_source, ?)
        WHERE id = ?
        """,
        (last_funding_rate, funding_interval_hours, SNAPSHOT_SOURCE_KLINE, row["id"]),
    )
    return True

def get_futures_metric_history(
    conn: sqlite3.Connection,
    token_id: int,
    *,
    since_days: int | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    query = """
        SELECT captured_at, has_futures, funding_rate, last_funding_rate,
               funding_interval_hours, futures_ls_position_ratio
        FROM snapshots
        WHERE token_id = ?
          AND (
                has_futures = 1
             OR funding_rate IS NOT NULL
             OR last_funding_rate IS NOT NULL
             OR futures_ls_position_ratio IS NOT NULL
          )
    """
    params: list[Any] = [token_id]
    if since_days is not None:
        query += " AND captured_at >= ?"
        params.append(cutoff_iso(days=since_days))
    query += " ORDER BY captured_at ASC"
    if since_days is None:
        query += " LIMIT ?"
        params.append(limit)
    return [dict(r) for r in conn.execute(query, params).fetchall()]

def get_snapshot_history(
    conn: sqlite3.Connection,
    token_id: int,
    limit: int = 500,
    since_days: int | None = None,
) -> list[sqlite3.Row]:
    token = conn.execute(
        """
        SELECT is_spot_only, spot_pair,
               COALESCE(graduated_spot, 0) AS graduated_spot,
               COALESCE(is_manual, 0) AS is_manual
        FROM tokens WHERE id = ?
        """,
        (token_id,),
    ).fetchone()
    is_spot_only = bool(token and int(token["is_spot_only"] or 0) == 1)
    # Graduated / manual Alpha-style tokens prefer snapshot history unless explicitly
    # switched to spot-price mode (is_spot_only=1).
    prefer_alpha_history = bool(
        token
        and not is_spot_only
        and (
            int(token["graduated_spot"] or 0) == 1
            or int(token["is_manual"] or 0) == 1
        )
    )

    kline_query = """
        SELECT open_time AS captured_at, close AS price, volume AS volume_24h
        FROM spot_klines
        WHERE token_id = ? AND interval = '1h'
    """
    kline_params: list[Any] = [token_id]
    if since_days is not None:
        kline_query += " AND open_time >= ?"
        kline_params.append(cutoff_iso(days=since_days))
    kline_query += " ORDER BY open_time ASC"
    if since_days is None:
        kline_query += " LIMIT ?"
        kline_params.append(limit)
    kline_rows = conn.execute(kline_query, kline_params).fetchall()

    if is_spot_only and kline_rows:
        return [
            {
                "token_id": token_id,
                "captured_at": kr["captured_at"],
                "price": kr["price"],
                "holders": None,
                "top10_pct": None,
                "volume_24h": kr["volume_24h"],
                "listing_cex": 1,
                "has_futures": 0,
            }
            for kr in kline_rows
        ]  # type: ignore[return-value]

    if since_days is not None:
        since = cutoff_iso(days=since_days)
        rows = conn.execute(
            """
            SELECT * FROM snapshots
            WHERE token_id = ? AND captured_at >= ?
            ORDER BY captured_at ASC
            """,
            (token_id, since),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM snapshots
            WHERE token_id = ?
            ORDER BY captured_at ASC
            LIMIT ?
            """,
            (token_id, limit),
        ).fetchall()

    has_onchain = any(
        r["top10_pct"] is not None or r["holders"] is not None for r in rows
    )
    # Prefer snapshot rows only when chain/Alpha metrics exist; otherwise fall back to klines.
    if has_onchain and (prefer_alpha_history or not is_spot_only):
        return rows

    kline_query = """
        SELECT open_time AS captured_at, close AS price, volume AS volume_24h
        FROM spot_klines
        WHERE token_id = ? AND interval = '1h'
    """
    kline_params: list[Any] = [token_id]
    if since_days is not None:
        kline_query += " AND open_time >= ?"
        kline_params.append(cutoff_iso(days=since_days))
    kline_query += " ORDER BY open_time ASC"
    if since_days is None:
        kline_query += " LIMIT ?"
        kline_params.append(limit)

    kline_rows = conn.execute(kline_query, kline_params).fetchall()
    if not kline_rows:
        return rows

    if not rows:
        merged: list[dict[str, Any]] = []
        for kr in kline_rows:
            merged.append(
                {
                    "token_id": token_id,
                    "captured_at": kr["captured_at"],
                    "price": kr["price"],
                    "holders": None,
                    "top10_pct": None,
                    "volume_24h": kr["volume_24h"],
                    "listing_cex": 1,
                    "has_futures": 0,
                }
            )
        return merged  # type: ignore[return-value]

    return rows

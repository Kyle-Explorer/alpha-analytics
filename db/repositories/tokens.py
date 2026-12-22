from __future__ import annotations

import json
import sqlite3
from typing import Any

from db.chain_utils import normalize_contract_address, validate_contract_address
from db.timezone import now_iso

DEFAULT_TIER0_COLLECT_INTERVAL_MINUTES = 15


_ANALYSIS_FIELDS = (
    "id", "symbol", "source_type", "is_spot_only", "offline", "is_manual",
    "graduated_spot", "tier", "collect_interval_minutes", "spot_pair", "spot_source_kind",
)


def get_analysis_tokens(conn):
    # One compact JSON array avoids Hrana's type envelope for every field.
    columns = ", ".join(_ANALYSIS_FIELDS)
    query, params = _token_query(columns, include_offline=True)
    row = conn.execute(
        f"SELECT json_group_array(json_array({columns})) FROM ({query})", params
    ).fetchone()
    return [dict(zip(_ANALYSIS_FIELDS, values, strict=True)) for values in json.loads(row[0])]


def get_tokens(
    conn: sqlite3.Connection,
    watchlist_only: bool = False,
    symbols: list[str] | None = None,
    include_offline: bool = False,
    include_stock: bool = False,
    hide_zombie_archived: bool = True,
) -> list[sqlite3.Row]:
    query, params = _token_query(
        "*", watchlist_only, symbols, include_offline, include_stock, hide_zombie_archived,
    )
    return conn.execute(query, params).fetchall()


def _token_query(columns, watchlist_only=False, symbols=None, include_offline=False,
                 include_stock=False, hide_zombie_archived=True):
    query = f"SELECT {columns} FROM tokens WHERE 1=1"
    params: list[Any] = []
    if not include_offline:
        query += " AND (offline = 0 OR is_manual = 1 OR COALESCE(graduated_spot, 0) = 1)"
    if hide_zombie_archived:
        query += """
            AND NOT (
                COALESCE(offline, 0) = 1
                AND COALESCE(is_manual, 0) = 0
                AND COALESCE(graduated_spot, 0) = 0
                AND COALESCE(tier, 0) >= 10
                AND NOT EXISTS (SELECT 1 FROM snapshots s WHERE s.token_id = tokens.id)
            )
        """
    if not include_stock:
        query += " AND is_stock = 0"
    if watchlist_only:
        query += " AND id IN (SELECT token_id FROM watchlist)"
    if symbols:
        placeholders = ",".join("?" * len(symbols))
        query += f" AND symbol IN ({placeholders})"
        params.extend(symbols)
    return query + " ORDER BY symbol", params


def get_token_counts(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute(
        """
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN is_stock = 0 THEN 1 ELSE 0 END) AS non_stock,
            SUM(
                CASE WHEN is_stock = 0 AND (
                    offline = 0 OR is_manual = 1 OR COALESCE(graduated_spot, 0) = 1
                ) THEN 1 ELSE 0 END
            ) AS active,
            SUM(
                CASE WHEN is_stock = 0 AND offline = 1 AND is_manual = 0
                    AND COALESCE(graduated_spot, 0) = 0 THEN 1 ELSE 0 END
            ) AS offline,
            SUM(CASE WHEN is_stock = 1 THEN 1 ELSE 0 END) AS stock,
            SUM(CASE WHEN is_manual = 1 AND is_stock = 0 THEN 1 ELSE 0 END) AS manual
        FROM tokens
        """
    ).fetchone()
    return {k: int(row[k] or 0) for k in row.keys()}


def get_token_by_id(conn: sqlite3.Connection, token_id: int):
    return conn.execute("SELECT * FROM tokens WHERE id = ?", (token_id,)).fetchone()


def get_collectible_tokens(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Tokens due for collection scheduling.

    Alpha API ``offline=1`` no longer blocks collection for:
    - tiers 0–1 (high-attention; keep original interval)
    - any Alpha row that already has snapshots (probe until resume / archive)
    Permanent stop is still ``tier >= 10`` (or stock).
    """
    return conn.execute(
        """
        SELECT * FROM tokens
        WHERE is_stock = 0 AND tier < 10
          AND (
            offline = 0
            OR is_manual = 1
            OR COALESCE(graduated_spot, 0) = 1
            OR (
              COALESCE(source_type, 'alpha') = 'alpha'
              AND (
                COALESCE(tier, 1) <= 1
                OR EXISTS (
                  SELECT 1 FROM snapshots s WHERE s.token_id = tokens.id LIMIT 1
                )
              )
            )
          )
        ORDER BY tier ASC, symbol ASC
        """
    ).fetchall()


def get_offline_alpha_with_reasons(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT
            t.id, t.symbol, t.alpha_id, t.name, t.last_collected_at, t.updated_at,
            t.spot_listed_at, t.futures_listed_at, s.top10_pct, s.captured_at AS last_snapshot_at,
            s.has_futures, s.listing_cex,
            (SELECT COUNT(*) FROM snapshots WHERE token_id = t.id) AS snapshot_count,
            r.reason_type, r.reason_label, r.confidence, r.evidence_source, r.evidence_url,
            r.evidence_title, r.related_token_id, r.resolved_by, rt.symbol AS related_symbol
        FROM tokens t
        LEFT JOIN (
            SELECT s1.token_id, s1.top10_pct, s1.captured_at, s1.has_futures, s1.listing_cex
            FROM snapshots s1
            JOIN (
                SELECT token_id, MAX(captured_at) AS max_captured_at FROM snapshots GROUP BY token_id
            ) x ON x.token_id = s1.token_id AND x.max_captured_at = s1.captured_at
        ) s ON s.token_id = t.id
        LEFT JOIN token_lifecycle_reasons r ON r.token_id = t.id
        LEFT JOIN tokens rt ON rt.id = r.related_token_id
        WHERE t.offline = 1 AND t.is_manual = 0 AND t.is_stock = 0
          AND COALESCE(t.graduated_spot, 0) = 0
        ORDER BY CASE r.reason_type WHEN 'alpha_removed_unverified' THEN 0 ELSE 1 END,
                 r.confidence IS NULL, t.symbol
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_delisted_tokens(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return get_offline_alpha_with_reasons(conn)


def get_lifecycle_reason(conn: sqlite3.Connection, token_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT r.*, rt.symbol AS related_symbol
        FROM token_lifecycle_reasons r
        LEFT JOIN tokens rt ON rt.id = r.related_token_id
        WHERE r.token_id = ?
        """,
        (token_id,),
    ).fetchone()
    return dict(row) if row else None

def upsert_token(conn: sqlite3.Connection, token: dict[str, Any]) -> int:
    now = now_iso()
    chain_id = str(token["chain_id"])
    contract = normalize_contract_address(chain_id, token["contract_address"] or "")

    existing = conn.execute(
        """
        SELECT id, alpha_id, is_manual, COALESCE(graduated_spot, 0) AS graduated_spot
        FROM tokens
        WHERE chain_id = ? AND contract_address = ?
        """,
        (chain_id, contract),
    ).fetchone()

    if existing:
        protect = int(existing["is_manual"] or 0) == 1 or int(existing["graduated_spot"] or 0) == 1
        conn.execute(
            """
            UPDATE tokens SET
                alpha_id = ?,
                symbol = ?,
                name = COALESCE(?, name),
                chain_name = ?,
                listing_time = COALESCE(?, listing_time),
                alpha_listed_at = COALESCE(?, alpha_listed_at),
                offline = CASE WHEN ? THEN 0 ELSE ? END,
                source_type = CASE WHEN ? THEN source_type ELSE ? END,
                is_stock = CASE WHEN ? THEN is_stock ELSE ? END,
                spot_pair = COALESCE(?, spot_pair),
                spot_source_kind = COALESCE(?, spot_source_kind),
                market_cap_rank = COALESCE(?, market_cap_rank),
                is_spot_only = CASE WHEN ? THEN is_spot_only ELSE COALESCE(?, is_spot_only) END,
                spot_listed_at = COALESCE(?, spot_listed_at),
                updated_at = ?
            WHERE id = ?
            """,
            (
                token["alpha_id"],
                token["symbol"],
                token.get("name"),
                token.get("chain_name"),
                token.get("listing_time"),
                token.get("alpha_listed_at"),
                protect,
                token.get("offline", 0),
                protect,
                token.get("source_type", "alpha"),
                protect,
                token.get("is_stock", 0),
                token.get("spot_pair"),
                token.get("spot_source_kind"),
                token.get("market_cap_rank"),
                protect,
                token.get("is_spot_only"),
                token.get("spot_listed_at"),
                now,
                existing["id"],
            ),
        )
        return int(existing["id"])

    conn.execute(
        """
        INSERT INTO tokens (
            alpha_id, symbol, name, chain_id, chain_name, contract_address,
            listing_time, alpha_listed_at, offline, source_type, is_stock, is_manual, tier,
            tier_locked, spot_pair, spot_source_kind, market_cap_rank, is_spot_only,
            spot_listed_at, graduated_spot, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(alpha_id) DO UPDATE SET
            symbol = excluded.symbol,
            name = excluded.name,
            chain_id = excluded.chain_id,
            chain_name = excluded.chain_name,
            contract_address = excluded.contract_address,
            listing_time = excluded.listing_time,
            alpha_listed_at = COALESCE(tokens.alpha_listed_at, excluded.alpha_listed_at),
            offline = CASE
                WHEN tokens.is_manual = 1 OR COALESCE(tokens.graduated_spot, 0) = 1 THEN 0
                ELSE excluded.offline
            END,
            source_type = CASE
                WHEN tokens.is_manual = 1 OR COALESCE(tokens.graduated_spot, 0) = 1
                THEN tokens.source_type ELSE excluded.source_type
            END,
            is_stock = CASE
                WHEN tokens.is_manual = 1 OR COALESCE(tokens.graduated_spot, 0) = 1
                THEN tokens.is_stock ELSE excluded.is_stock
            END,
            spot_pair = COALESCE(excluded.spot_pair, tokens.spot_pair),
            spot_source_kind = COALESCE(excluded.spot_source_kind, tokens.spot_source_kind),
            market_cap_rank = COALESCE(excluded.market_cap_rank, tokens.market_cap_rank),
            is_spot_only = CASE
                WHEN tokens.is_manual = 1 OR COALESCE(tokens.graduated_spot, 0) = 1
                THEN tokens.is_spot_only ELSE excluded.is_spot_only
            END,
            spot_listed_at = COALESCE(tokens.spot_listed_at, excluded.spot_listed_at),
            graduated_spot = COALESCE(tokens.graduated_spot, excluded.graduated_spot),
            updated_at = excluded.updated_at
        """,
        (
            token["alpha_id"],
            token["symbol"],
            token.get("name"),
            chain_id,
            token.get("chain_name"),
            contract,
            token.get("listing_time"),
            token.get("alpha_listed_at"),
            token.get("offline", 0),
            token.get("source_type", "alpha"),
            token.get("is_stock", 0),
            token.get("is_manual", 0),
            token.get("tier", 1),
            token.get("tier_locked", 0),
            token.get("spot_pair"),
            token.get("spot_source_kind"),
            token.get("market_cap_rank"),
            token.get("is_spot_only", 0),
            token.get("spot_listed_at"),
            token.get("graduated_spot", 0),
            now,
        ),
    )
    row = conn.execute(
        "SELECT id FROM tokens WHERE alpha_id = ?",
        (token["alpha_id"],),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id FROM tokens WHERE chain_id = ? AND contract_address = ?",
            (chain_id, contract),
        ).fetchone()
    return int(row["id"])

def get_token_by_spot_pair(conn: sqlite3.Connection, spot_pair: str):
    return conn.execute(
        "SELECT * FROM tokens WHERE spot_pair = ? LIMIT 1",
        (spot_pair.upper(),),
    ).fetchone()

def tag_spot_universe_metadata(
    conn: sqlite3.Connection,
    token_id: int,
    *,
    spot_pair: str | None = None,
    spot_source_kind: str | None = None,
    market_cap_rank: int | None = None,
    spot_listed_at: str | None = None,
) -> None:
    conn.execute(
        """
        UPDATE tokens SET
            spot_pair = COALESCE(?, spot_pair),
            spot_source_kind = COALESCE(?, spot_source_kind),
            market_cap_rank = COALESCE(?, market_cap_rank),
            spot_listed_at = COALESCE(?, spot_listed_at),
            updated_at = ?
        WHERE id = ?
        """,
        (
            spot_pair,
            spot_source_kind,
            market_cap_rank,
            spot_listed_at,
            now_iso(),
            token_id,
        ),
    )

def upsert_spot_klines(
    conn: sqlite3.Connection,
    token_id: int,
    klines: list[list[Any]],
    *,
    interval: str = "1h",
) -> int:
    from db.timezone import APP_TZ
    from datetime import datetime

    values = []
    for row in klines:
        if len(row) < 6:
            continue
        opened = datetime.fromtimestamp(int(row[0]) / 1000, tz=APP_TZ).replace(microsecond=0)
        values.append((token_id, interval, opened.isoformat(), *(float(v) for v in row[1:6])))

    # A rolling 500-candle response overlaps almost entirely with the last one.
    for offset in range(0, len(values), 100):
        batch = values[offset:offset + 100]
        placeholders = ",".join(["(?,?,?,?,?,?,?,?)"] * len(batch))
        conn.execute(
            f"""
            INSERT INTO spot_klines (
                token_id, interval, open_time, open, high, low, close, volume
            ) VALUES {placeholders}
            ON CONFLICT(token_id, interval, open_time) DO UPDATE SET
                open = excluded.open, high = excluded.high, low = excluded.low,
                close = excluded.close, volume = excluded.volume
            WHERE (open, high, low, close, volume) IS NOT
                  (excluded.open, excluded.high, excluded.low, excluded.close, excluded.volume)
            """,
            tuple(v for row in batch for v in row),
        )
    return len(values)


def get_token_by_contract(
    conn: sqlite3.Connection, chain_id: str, contract_address: str
):
    contract = normalize_contract_address(chain_id, contract_address)
    return conn.execute(
        """
        SELECT id, symbol, alpha_id, is_manual, source_type, offline, tier
        FROM tokens
        WHERE chain_id = ? AND contract_address = ?
        """,
        (str(chain_id), contract),
    ).fetchone()

def add_custom_token(
    conn: sqlite3.Connection,
    symbol: str,
    chain_id: str,
    contract_address: str,
    name: str | None = None,
    tier: int = 1,
    tier_locked: bool = False,
    collect_interval_minutes: int | None = None,
) -> tuple[int, bool]:
    """Add or promote an existing token to manual tracking.

    Returns (token_id, was_existing).
    """
    chain_id = str(chain_id)
    validate_contract_address(chain_id, contract_address)
    contract_address = normalize_contract_address(chain_id, contract_address)
    symbol = symbol.strip().upper()
    now = now_iso()

    if tier == 0:
        tier_locked = True
        if collect_interval_minutes is None or collect_interval_minutes <= 0:
            collect_interval_minutes = DEFAULT_TIER0_COLLECT_INTERVAL_MINUTES
    else:
        collect_interval_minutes = None

    existing = conn.execute(
        """
        SELECT id, alpha_id, symbol FROM tokens
        WHERE chain_id = ? AND contract_address = ?
        """,
        (chain_id, contract_address),
    ).fetchone()

    if existing:
        # Keep official Alpha symbol when contract already exists on the list.
        use_symbol = symbol
        if not str(existing["alpha_id"]).startswith("CUSTOM:"):
            use_symbol = existing["symbol"]
        conn.execute(
            """
            UPDATE tokens SET
                symbol = ?,
                name = COALESCE(?, name, ?),
                offline = 0,
                is_manual = 1,
                source_type = CASE
                    WHEN alpha_id LIKE 'CUSTOM:%' THEN 'custom'
                    ELSE source_type
                END,
                tier = ?,
                tier_locked = ?,
                collect_interval_minutes = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                use_symbol,
                name,
                use_symbol,
                tier,
                1 if tier_locked else 0,
                collect_interval_minutes,
                now,
                existing["id"],
            ),
        )
        return int(existing["id"]), True

    alpha_id = f"CUSTOM:{chain_id}:{contract_address}"
    token_id = upsert_token(
        conn,
        {
            "alpha_id": alpha_id,
            "symbol": symbol,
            "name": name or symbol,
            "chain_id": chain_id,
            "chain_name": None,
            "contract_address": contract_address,
            "listing_time": None,
            "offline": 0,
            "source_type": "custom",
            "is_stock": 0,
            "is_manual": 1,
            "tier": tier,
            "tier_locked": 1 if tier_locked else 0,
        },
    )
    if tier == 0:
        conn.execute(
            """
            UPDATE tokens SET collect_interval_minutes = ?, tier_locked = 1
            WHERE id = ?
            """,
            (collect_interval_minutes, token_id),
        )
    return token_id, False

def set_token_tier(
    conn: sqlite3.Connection,
    token_id: int,
    tier: int,
    locked: bool = True,
    collect_interval_minutes: int | None = None,
) -> None:
    if tier == 0:
        locked = True
        if collect_interval_minutes is None or collect_interval_minutes <= 0:
            row = conn.execute(
                "SELECT collect_interval_minutes FROM tokens WHERE id = ?",
                (token_id,),
            ).fetchone()
            collect_interval_minutes = (
                int(row["collect_interval_minutes"])
                if row and row["collect_interval_minutes"]
                else DEFAULT_TIER0_COLLECT_INTERVAL_MINUTES
            )
    else:
        collect_interval_minutes = None

    conn.execute(
        """
        UPDATE tokens
        SET tier = ?, tier_locked = ?, collect_interval_minutes = ?,
            tier_updated_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            tier,
            1 if locked else 0,
            collect_interval_minutes,
            now_iso(),
            now_iso(),
            token_id,
        ),
    )

def set_collect_interval_minutes(
    conn: sqlite3.Connection,
    token_id: int,
    minutes: int,
) -> None:
    if minutes <= 0:
        raise ValueError("采集间隔必须大于 0 分钟")
    conn.execute(
        """
        UPDATE tokens
        SET collect_interval_minutes = ?, updated_at = ?
        WHERE id = ? AND tier = 0
        """,
        (minutes, now_iso(), token_id),
    )

def mark_token_collected(conn: sqlite3.Connection, token_id: int, captured_at: str) -> None:
    conn.execute(
        "UPDATE tokens SET last_collected_at = ?, updated_at = ? WHERE id = ?",
        (captured_at, now_iso(), token_id),
    )

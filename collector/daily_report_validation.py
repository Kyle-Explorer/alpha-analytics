from __future__ import annotations

import sqlite3

from db.timezone import parse_ts

# Binance 现货早已长期存在的基准资产；不应出现在「新上现货」日报中。
ESTABLISHED_BINANCE_SPOT_BASES = frozenset(
    {
        "BTC",
        "ETH",
        "BNB",
        "SOL",
        "XRP",
        "DOGE",
        "ADA",
        "TRX",
        "LINK",
        "AVAX",
        "DOT",
        "MATIC",
        "LTC",
        "BCH",
        "UNI",
        "ATOM",
        "ETC",
        "FIL",
        "NEAR",
        "APT",
    }
)

# Binance USDT 永续早已长期存在的基准资产；不应出现在「新上合约」日报中。
ESTABLISHED_BINANCE_FUTURES_BASES = ESTABLISHED_BINANCE_SPOT_BASES


def token_had_futures_before(
    conn: sqlite3.Connection,
    token_id: int,
    before_iso: str,
) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM snapshots
        WHERE token_id = ? AND captured_at < ? AND has_futures = 1
        LIMIT 1
        """,
        (token_id, before_iso),
    ).fetchone()
    return row is not None


def token_had_spot_listing_before(
    conn: sqlite3.Connection,
    token_id: int,
    before_iso: str,
) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM snapshots
        WHERE token_id = ? AND captured_at < ? AND listing_cex = 1
        LIMIT 1
        """,
        (token_id, before_iso),
    ).fetchone()
    return row is not None


def is_plausible_spot_listing_report(
    conn: sqlite3.Connection,
    *,
    token_id: int,
    symbol: str,
    event_time: str,
    is_spot_only: int | None,
    source_type: str | None,
) -> bool:
    sym = (symbol or "").upper()
    if int(is_spot_only or 0) == 1:
        return False
    if (source_type or "") == "spot_universe":
        return False
    if sym in ESTABLISHED_BINANCE_SPOT_BASES:
        return False
    event_dt = parse_ts(event_time)
    if event_dt is None:
        return False
    if token_had_spot_listing_before(conn, token_id, event_time):
        return False
    return True


def purge_invalid_spot_listed_events(conn: sqlite3.Connection) -> int:
    """Remove spot_listed events that should never have been emitted."""
    rows = conn.execute(
        """
        SELECT e.id, e.token_id, e.event_time, t.symbol, t.is_spot_only, t.source_type
        FROM events e
        JOIN tokens t ON t.id = e.token_id
        WHERE e.event_type = 'spot_listed'
        """
    ).fetchall()
    delete_ids: list[int] = []
    for row in rows:
        if not is_plausible_spot_listing_report(
            conn,
            token_id=int(row["token_id"]),
            symbol=row["symbol"],
            event_time=row["event_time"],
            is_spot_only=row["is_spot_only"],
            source_type=row["source_type"],
        ):
            delete_ids.append(int(row["id"]))
    if delete_ids:
        conn.executemany("DELETE FROM events WHERE id = ?", [(i,) for i in delete_ids])
    return len(delete_ids)


def is_plausible_futures_listing_report(
    conn: sqlite3.Connection,
    *,
    token_id: int,
    symbol: str,
    event_time: str,
    is_spot_only: int | None,
) -> bool:
    sym = (symbol or "").upper()
    # 现货池代币仅同步合约字段，0→1 多为回填/首次采集，不是 Alpha 生命周期「上合约」。
    if int(is_spot_only or 0) == 1:
        return False
    if sym in ESTABLISHED_BINANCE_FUTURES_BASES:
        return False
    event_dt = parse_ts(event_time)
    if event_dt is None:
        return False
    if token_had_futures_before(conn, token_id, event_time):
        return False
    return True


def purge_invalid_futures_listed_events(conn: sqlite3.Connection) -> int:
    """Remove futures_listed events that should never have been emitted."""
    rows = conn.execute(
        """
        SELECT e.id, e.token_id, e.event_time, t.symbol, t.is_spot_only
        FROM events e
        JOIN tokens t ON t.id = e.token_id
        WHERE e.event_type = 'futures_listed'
        """
    ).fetchall()
    delete_ids: list[int] = []
    for row in rows:
        if not is_plausible_futures_listing_report(
            conn,
            token_id=int(row["token_id"]),
            symbol=row["symbol"],
            event_time=row["event_time"],
            is_spot_only=row["is_spot_only"],
        ):
            delete_ids.append(int(row["id"]))
    if delete_ids:
        conn.executemany("DELETE FROM events WHERE id = ?", [(i,) for i in delete_ids])
    return len(delete_ids)

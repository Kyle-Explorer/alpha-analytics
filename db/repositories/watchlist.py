from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from db.timezone import now_datetime, parse_ts


COHORT_FIELDS = (
    "top10_pct",
    "smart_money_pct",
    "kol_pct",
    "dev_pct",
)


def add_to_watchlist(conn: sqlite3.Connection, token_id: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO watchlist (token_id) VALUES (?)",
        (token_id,),
    )


def remove_from_watchlist(conn: sqlite3.Connection, token_id: int) -> None:
    conn.execute("DELETE FROM watchlist WHERE token_id = ?", (token_id,))


def get_watchlist(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT t.* FROM tokens t
        JOIN watchlist w ON w.token_id = t.id
        WHERE t.is_stock = 0
        ORDER BY t.symbol
        """
    ).fetchall()


def _metric_at_or_before(
    conn: sqlite3.Connection,
    token_id: int,
    metric: str,
    cutoff_at: str,
) -> float | None:
    row = conn.execute(
        f"""
        SELECT {metric} AS value
        FROM snapshots
        WHERE token_id = ?
          AND captured_at <= ?
          AND {metric} IS NOT NULL
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (token_id, cutoff_at),
    ).fetchone()
    if row is None or row["value"] is None:
        return None
    return float(row["value"])


def _delta(current: float | None, baseline: float | None) -> float | None:
    if current is None or baseline is None:
        return None
    return round(current - baseline, 6)


def get_watchlist_cohort_board(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Watchlist tokens with latest cohort fields and 2h/1d deltas."""
    tokens = get_watchlist(conn)
    board: list[dict[str, Any]] = []
    for token in tokens:
        item = dict(token)
        token_id = int(token["id"])
        latest = conn.execute(
            """
            SELECT captured_at, top10_pct, smart_money_pct, kol_pct, dev_pct, holders
            FROM snapshots
            WHERE token_id = ?
            ORDER BY captured_at DESC
            LIMIT 1
            """,
            (token_id,),
        ).fetchone()
        if latest is None:
            item.update(
                {
                    "captured_at": None,
                    "has_cohort_data": False,
                    **{f: None for f in COHORT_FIELDS},
                    **{f"{f}_delta_2h": None for f in COHORT_FIELDS},
                    **{f"{f}_delta_1d": None for f in COHORT_FIELDS},
                }
            )
            board.append(item)
            continue

        latest_at = latest["captured_at"]
        dt = parse_ts(latest_at) or now_datetime()
        cutoff_2h = (dt - timedelta(hours=2)).replace(microsecond=0).isoformat()
        cutoff_1d = (dt - timedelta(hours=24)).replace(microsecond=0).isoformat()
        has_cohort = any(latest[f] is not None for f in ("smart_money_pct", "kol_pct", "dev_pct", "top10_pct"))
        item["captured_at"] = latest_at
        item["has_cohort_data"] = has_cohort
        item["holders"] = latest["holders"]
        for field in COHORT_FIELDS:
            current = float(latest[field]) if latest[field] is not None else None
            item[field] = current
            item[f"{field}_delta_2h"] = _delta(
                current, _metric_at_or_before(conn, token_id, field, cutoff_2h)
            )
            item[f"{field}_delta_1d"] = _delta(
                current, _metric_at_or_before(conn, token_id, field, cutoff_1d)
            )
        board.append(item)
    return board

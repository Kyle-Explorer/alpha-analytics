from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Callable

from db.timezone import parse_ts


def batch_top10_change_24h_map(
    conn: sqlite3.Connection, items: list[dict[str, Any]]
) -> dict[int, float | None]:
    """Compute 24h top10 delta for many rows in one snapshot scan."""
    targets: list[tuple[int, datetime, float]] = []
    for item in items:
        token_id = item.get("token_id")
        latest_top10 = item.get("top10_pct")
        latest_at = parse_ts(item.get("captured_at"))
        if token_id is None or latest_top10 is None or latest_at is None:
            continue
        targets.append((int(token_id), latest_at, float(latest_top10)))

    if not targets:
        return {}

    token_ids = sorted({tid for tid, _, _ in targets})
    min_cutoff = min(at - timedelta(hours=24) for _, at, _ in targets).replace(microsecond=0)
    placeholders = ",".join("?" * len(token_ids))
    rows = conn.execute(
        f"""
        SELECT token_id, captured_at, top10_pct
        FROM snapshots
        WHERE token_id IN ({placeholders})
          AND top10_pct IS NOT NULL
          AND captured_at >= ?
        ORDER BY token_id, captured_at
        """,
        (*token_ids, min_cutoff.isoformat()),
    ).fetchall()

    history: dict[int, list[tuple[datetime, float]]] = defaultdict(list)
    for row in rows:
        ts = parse_ts(row["captured_at"])
        if ts is not None:
            history[int(row["token_id"])].append((ts, float(row["top10_pct"])))

    result: dict[int, float | None] = {}
    for token_id, latest_at, latest_top10 in targets:
        cutoff = latest_at - timedelta(hours=24)
        baseline: float | None = None
        for ts, pct in reversed(history.get(token_id, [])):
            if ts <= cutoff:
                baseline = pct
                break
        result[token_id] = round(latest_top10 - baseline, 4) if baseline is not None else None
    return result


def batch_previous_funding_fields_map(
    conn: sqlite3.Connection, token_ids: list[int]
) -> dict[int, dict[str, Any]]:
    if not token_ids:
        return {}
    placeholders = ",".join("?" * len(token_ids))
    rows = conn.execute(
        f"""
        SELECT token_id, funding_rate, last_funding_rate, funding_interval_hours,
               next_funding_time, futures_open_interest, futures_ls_account_ratio,
               futures_ls_position_ratio
        FROM snapshots
        WHERE token_id IN ({placeholders})
          AND (
                funding_rate IS NOT NULL
             OR last_funding_rate IS NOT NULL
             OR funding_interval_hours IS NOT NULL
             OR futures_open_interest IS NOT NULL
             OR futures_ls_account_ratio IS NOT NULL
             OR futures_ls_position_ratio IS NOT NULL
          )
        ORDER BY token_id, captured_at DESC
        """,
        token_ids,
    ).fetchall()
    result: dict[int, dict[str, Any]] = {}
    for row in rows:
        tid = int(row["token_id"])
        if tid not in result:
            result[tid] = dict(row)
    return result


def coalesce_funding_display(
    item: dict[str, Any],
    prev: dict[str, Any],
) -> dict[str, Any]:
    for field in (
        "funding_rate",
        "last_funding_rate",
        "funding_interval_hours",
        "futures_open_interest",
        "futures_ls_account_ratio",
        "futures_ls_position_ratio",
    ):
        if item.get(field) is None and prev.get(field) is not None:
            item[field] = prev[field]
    if item.get("funding_rate") is None and item.get("last_funding_rate") is not None:
        item["funding_rate"] = item["last_funding_rate"]
    if item.get("last_funding_rate") is None and item.get("funding_rate") is not None:
        item["last_funding_rate"] = item["funding_rate"]
    if item.get("funding_interval_hours") is None:
        item["funding_interval_hours"] = prev.get("funding_interval_hours") or 8
    return item


def enrich_table_rows_bulk(
    conn: sqlite3.Connection,
    rows: list,
    *,
    get_previous_funding_fields: Callable[[sqlite3.Connection, int], dict[str, Any]],
) -> list[dict[str, Any]]:
    items = [dict(row) for row in rows]
    top10_map = batch_top10_change_24h_map(conn, items)
    funding_ids = [
        int(item["token_id"])
        for item in items
        if item.get("token_id") is not None and item.get("has_futures") == 1
    ]
    # Cloud rows retain missing metrics rather than silently borrowing older observations.
    remote = getattr(conn, "is_remote", False)
    funding_map = {} if remote else batch_previous_funding_fields_map(conn, funding_ids)
    result: list[dict[str, Any]] = []
    for item in items:
        token_id = item.get("token_id")
        if token_id is not None:
            item["top10_change_24h"] = top10_map.get(int(token_id))
            prev = funding_map.get(int(token_id))
            if not remote and item.get("has_futures") == 1:
                if prev is None:
                    prev = get_previous_funding_fields(conn, int(token_id))
                item = coalesce_funding_display(item, prev)
        else:
            item["top10_change_24h"] = None
        result.append(item)
    return result

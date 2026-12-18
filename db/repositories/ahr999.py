from __future__ import annotations

import json
import sqlite3
from typing import Any

from db.timezone import now_iso

SOURCE_MANUAL_IMPORT = "manual_import"
SOURCE_AUTO_CONFIRMED = "auto_confirmed"

CANDIDATE_PENDING = "pending"
CANDIDATE_CONFIRMED = "confirmed"
CANDIDATE_REJECTED = "rejected"

POINT_TYPE_HIGH = "高点"
POINT_TYPE_LOW = "低点"


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    item["is_extreme"] = bool(item.get("is_extreme"))
    if item.get("reason_json"):
        try:
            item["reason"] = json.loads(item["reason_json"])
        except json.JSONDecodeError:
            item["reason"] = {}
    return item


def upsert_daily(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO ahr999_daily (
            date, btc_close, btc_ma200, btc_gma200, growth_value, ahr999,
            formula_version, source, coinglass_ahr999, calibration_delta,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(date) DO UPDATE SET
            btc_close = excluded.btc_close,
            btc_ma200 = excluded.btc_ma200,
            btc_gma200 = excluded.btc_gma200,
            growth_value = excluded.growth_value,
            ahr999 = excluded.ahr999,
            formula_version = excluded.formula_version,
            source = excluded.source,
            coinglass_ahr999 = COALESCE(excluded.coinglass_ahr999, ahr999_daily.coinglass_ahr999),
            calibration_delta = COALESCE(excluded.calibration_delta, ahr999_daily.calibration_delta),
            updated_at = excluded.updated_at
        """,
        (
            row["date"],
            row["btc_close"],
            row.get("btc_ma200"),
            row.get("btc_gma200"),
            row.get("growth_value"),
            row.get("ahr999"),
            row.get("formula_version", "v1"),
            row.get("source", "binance"),
            row.get("coinglass_ahr999"),
            row.get("calibration_delta"),
            ts,
            ts,
        ),
    )


def update_calibration(
    conn: sqlite3.Connection,
    date: str,
    *,
    coinglass_ahr999: float,
    calibration_delta: float,
) -> None:
    conn.execute(
        """
        UPDATE ahr999_daily
        SET coinglass_ahr999 = ?, calibration_delta = ?, updated_at = ?
        WHERE date = ?
        """,
        (coinglass_ahr999, calibration_delta, now_iso(), date),
    )


def get_daily_series(
    conn: sqlite3.Connection,
    *,
    since_date: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM ahr999_daily"
    params: list[Any] = []
    if since_date:
        sql += " WHERE date >= ?"
        params.append(since_date)
    sql += " ORDER BY date ASC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def get_latest_daily(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM ahr999_daily ORDER BY date DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def insert_turning_point(conn: sqlite3.Connection, point: dict[str, Any]) -> int:
    ts = now_iso()
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO ahr999_turning_points (
            date, date_precision, point_type, is_extreme, ahr999, btc_price,
            btc_price_date, related_btc_price, related_btc_date, ahr999_btc_ratio,
            note, source, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            point["date"],
            point.get("date_precision", "day"),
            point["point_type"],
            1 if point.get("is_extreme") else 0,
            point.get("ahr999"),
            point.get("btc_price"),
            point.get("btc_price_date"),
            point.get("related_btc_price"),
            point.get("related_btc_date"),
            point.get("ahr999_btc_ratio"),
            point.get("note") or "",
            point.get("source", SOURCE_MANUAL_IMPORT),
            ts,
            ts,
        ),
    )
    return int(cur.lastrowid or 0)


def get_turning_points(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM ahr999_turning_points ORDER BY date ASC"
    ).fetchall()
    return [_row_to_dict(r) for r in rows]


def turning_point_exists(conn: sqlite3.Connection, date: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM ahr999_turning_points WHERE date = ? LIMIT 1",
        (date,),
    ).fetchone()
    return row is not None


def upsert_candidate(conn: sqlite3.Connection, candidate: dict[str, Any]) -> int:
    ts = now_iso()
    existing = conn.execute(
        """
        SELECT id, status FROM ahr999_turning_point_candidates
        WHERE date = ? AND point_type = ?
        """,
        (candidate["date"], candidate["point_type"]),
    ).fetchone()
    if existing and existing["status"] != CANDIDATE_PENDING:
        return int(existing["id"])
    reason_json = json.dumps(candidate.get("reason") or {}, ensure_ascii=False)
    if existing:
        conn.execute(
            """
            UPDATE ahr999_turning_point_candidates SET
                ahr999 = ?, btc_price = ?, score = ?, reason_json = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                candidate.get("ahr999"),
                candidate.get("btc_price"),
                candidate.get("score"),
                reason_json,
                ts,
                existing["id"],
            ),
        )
        return int(existing["id"])
    cur = conn.execute(
        """
        INSERT INTO ahr999_turning_point_candidates (
            date, point_type, ahr999, btc_price, score, reason_json,
            status, note, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            candidate["date"],
            candidate["point_type"],
            candidate.get("ahr999"),
            candidate.get("btc_price"),
            candidate.get("score"),
            reason_json,
            CANDIDATE_PENDING,
            candidate.get("note") or "",
            ts,
            ts,
        ),
    )
    return int(cur.lastrowid)


def get_candidates(
    conn: sqlite3.Connection,
    *,
    status: str | None = CANDIDATE_PENDING,
) -> list[dict[str, Any]]:
    if status:
        rows = conn.execute(
            """
            SELECT * FROM ahr999_turning_point_candidates
            WHERE status = ?
            ORDER BY date DESC
            """,
            (status,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM ahr999_turning_point_candidates ORDER BY date DESC"
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def set_candidate_status(
    conn: sqlite3.Connection,
    candidate_id: int,
    status: str,
    *,
    note: str | None = None,
) -> None:
    fields = ["status = ?", "updated_at = ?"]
    values: list[Any] = [status, now_iso()]
    if note is not None:
        fields.append("note = ?")
        values.append(note)
    values.append(candidate_id)
    conn.execute(
        f"UPDATE ahr999_turning_point_candidates SET {', '.join(fields)} WHERE id = ?",
        values,
    )


def get_candidate_by_id(conn: sqlite3.Connection, candidate_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM ahr999_turning_point_candidates WHERE id = ?",
        (candidate_id,),
    ).fetchone()
    return _row_to_dict(row)


def count_turning_points(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS c FROM ahr999_turning_points").fetchone()
    return int(row["c"] or 0)

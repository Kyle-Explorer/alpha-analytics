from __future__ import annotations

import json
import sqlite3

from db.timezone import now_iso

META_ALPHA_OFFLINE_BASELINE = "alpha_offline_baseline_v1"


def alpha_offline_baseline_ready(conn) -> bool:
    row = conn.execute(
        "SELECT value FROM app_meta WHERE key = ?",
        (META_ALPHA_OFFLINE_BASELINE,),
    ).fetchone()
    return row is not None


def ensure_alpha_offline_baseline(conn) -> bool:
    """Record baseline without emitting events. Returns True if tracking was already active."""
    if alpha_offline_baseline_ready(conn):
        return True
    conn.execute(
        """
        INSERT INTO app_meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (META_ALPHA_OFFLINE_BASELINE, now_iso()),
    )
    return False


def alpha_offline_lifecycle_recorded(conn, token_id: int) -> bool:
    """Permanent dedupe: each token may have at most one Alpha offline lifecycle event."""
    row = conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ?
          AND event_type IN ('alpha_offline_detected', 'alpha_delisted', 'alpha_graduated_spot')
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    return row is not None


def token_graduated_to_spot(conn, token_id: int) -> bool:
    """Alpha offline because token moved to spot (Alpha/spot cannot coexist)."""
    row = conn.execute(
        "SELECT spot_listed_at FROM tokens WHERE id = ?",
        (token_id,),
    ).fetchone()
    if row and row["spot_listed_at"]:
        return True

    if conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ? AND event_type = 'spot_listed'
        LIMIT 1
        """,
        (token_id,),
    ).fetchone():
        return True

    if conn.execute(
        """
        SELECT 1 FROM snapshots
        WHERE token_id = ? AND listing_cex = 1
        LIMIT 1
        """,
        (token_id,),
    ).fetchone():
        return True

    snap = conn.execute(
        """
        SELECT listing_cex FROM snapshots
        WHERE token_id = ?
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    return bool(snap and int(snap["listing_cex"] or 0) == 1)


def graduate_event_time(conn, token_id: int) -> str | None:
    """Best-effort historical time for Alpha→spot graduation."""
    row = conn.execute(
        "SELECT spot_listed_at FROM tokens WHERE id = ?",
        (token_id,),
    ).fetchone()
    if row and row["spot_listed_at"]:
        return row["spot_listed_at"]

    ev = conn.execute(
        """
        SELECT event_time FROM events
        WHERE token_id = ? AND event_type = 'spot_listed'
        ORDER BY event_time ASC
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    if ev and ev["event_time"]:
        return ev["event_time"]

    snap = conn.execute(
        """
        SELECT captured_at FROM snapshots
        WHERE token_id = ? AND listing_cex = 1
        ORDER BY captured_at ASC
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    if snap and snap["captured_at"]:
        return snap["captured_at"]

    return None


def handle_alpha_offline_transition(
    db,
    conn,
    *,
    token_id: int,
    symbol: str,
    alpha_id: str,
    was_offline: int,
    new_offline: int,
    is_manual: int = 0,
) -> str | None:
    """Emit classified offline event on 0→1 transition after baseline is ready."""
    if is_manual:
        return None
    if was_offline != 0 or int(new_offline) != 1:
        return None
    if not alpha_offline_baseline_ready(conn):
        return None
    if alpha_offline_lifecycle_recorded(conn, token_id):
        return None

    db.insert_event(
        conn,
        {
            "token_id": token_id,
            "event_type": "alpha_offline_detected",
            "event_time": now_iso(),
            "title": f"{symbol}: Alpha API 标记为 offline（原因待判定）",
            "source": "auto",
            "metadata": {"alpha_id": alpha_id},
        },
    )
    return "alpha_offline_detected"


def repair_alpha_offline_events(conn: sqlite3.Connection) -> None:
    """One-time repair: remove misclassified/repeated Alpha offline lifecycle events."""
    graduated_ids: set[int] = set()
    for row in conn.execute("SELECT id FROM tokens").fetchall():
        if token_graduated_to_spot(conn, int(row["id"])):
            graduated_ids.add(int(row["id"]))

    if graduated_ids:
        placeholders = ",".join("?" * len(graduated_ids))
        conn.execute(
            f"""
            DELETE FROM events
            WHERE event_type = 'alpha_delisted'
              AND token_id IN ({placeholders})
            """,
            tuple(graduated_ids),
        )

    for token_id in graduated_ids:
        historical = graduate_event_time(conn, token_id)
        if not historical:
            continue
        conn.execute(
            """
            UPDATE events
            SET event_time = ?
            WHERE token_id = ? AND event_type = 'alpha_graduated_spot'
            """,
            (historical, token_id),
        )
        if conn.execute(
            """
            SELECT 1 FROM events
            WHERE token_id = ? AND event_type = 'alpha_graduated_spot'
            LIMIT 1
            """,
            (token_id,),
        ).fetchone():
            continue
        row = conn.execute(
            "SELECT symbol, alpha_id FROM tokens WHERE id = ?",
            (token_id,),
        ).fetchone()
        if not row:
            continue
        event_time = graduate_event_time(conn, token_id)
        if not event_time:
            continue
        conn.execute(
            """
            INSERT INTO events (token_id, event_type, event_time, title, source, metadata_json)
            VALUES (?, 'alpha_graduated_spot', ?, ?, 'auto', ?)
            """,
            (
                token_id,
                event_time,
                f"{row['symbol']}: Alpha 毕业上现货（离开 Alpha 列表）",
                json.dumps(
                    {"alpha_id": row["alpha_id"], "graduated": True, "repaired": True},
                    ensure_ascii=False,
                ),
            ),
        )

    dupes = conn.execute(
        """
        SELECT token_id, event_type, MIN(id) AS keep_id
        FROM events
        WHERE event_type IN ('alpha_delisted', 'alpha_graduated_spot')
        GROUP BY token_id, event_type
        HAVING COUNT(*) > 1
        """
    ).fetchall()
    for group in dupes:
        conn.execute(
            """
            DELETE FROM events
            WHERE token_id = ? AND event_type = ?
              AND id != ?
            """,
            (group["token_id"], group["event_type"], group["keep_id"]),
        )

    both = conn.execute(
        """
        SELECT token_id FROM events
        WHERE event_type IN ('alpha_delisted', 'alpha_graduated_spot')
        GROUP BY token_id
        HAVING COUNT(DISTINCT event_type) > 1
        """
    ).fetchall()
    for row in both:
        token_id = int(row["token_id"])
        if token_id in graduated_ids:
            conn.execute(
                """
                DELETE FROM events
                WHERE token_id = ? AND event_type = 'alpha_delisted'
                """,
                (token_id,),
            )

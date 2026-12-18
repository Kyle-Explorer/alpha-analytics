from __future__ import annotations

import json
import sqlite3
import hashlib
from typing import Any


def _json_or_none(value: Any) -> str | None:
    return json.dumps(value, ensure_ascii=False, sort_keys=True) if value else None


def _store_weights_version(conn: sqlite3.Connection, weights: dict[str, Any] | None) -> str | None:
    if not weights:
        return None
    payload = json.dumps(weights, ensure_ascii=False, sort_keys=True)
    version = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    conn.execute(
        """
        INSERT INTO app_meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (f"futures_probability_weights:{version}", payload),
    )
    conn.execute(
        """
        INSERT INTO app_meta (key, value) VALUES ('futures_probability_weights_latest', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (version,),
    )
    return version


def upsert_harvest_score(conn: sqlite3.Connection, score: dict[str, Any]) -> None:
    details_json = _json_or_none(score.get("details"))
    conn.execute(
        """
        INSERT OR REPLACE INTO harvest_scores (
            token_id, scored_at, harvest_score, phase, short_risk, details_json
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            score["token_id"],
            score["scored_at"],
            score["harvest_score"],
            score["phase"],
            score.get("short_risk", 0),
            details_json,
        ),
    )
    conn.execute(
        """
        INSERT INTO latest_harvest_scores (
            token_id, scored_at, harvest_score, phase, short_risk, details_json
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(token_id) DO UPDATE SET
            scored_at = excluded.scored_at,
            harvest_score = excluded.harvest_score,
            phase = excluded.phase,
            short_risk = excluded.short_risk,
            details_json = excluded.details_json
        """,
        (
            score["token_id"],
            score["scored_at"],
            score["harvest_score"],
            score["phase"],
            score.get("short_risk", 0),
            details_json,
        ),
    )


def upsert_futures_probability_score(conn: sqlite3.Connection, score: dict[str, Any]) -> None:
    features_json = _json_or_none(score.get("features"))
    details_json = _json_or_none(score.get("details"))
    explain_json = _json_or_none(score.get("score_explain"))
    weights_version = _store_weights_version(conn, score.get("weights"))
    conn.execute(
        """
        INSERT OR REPLACE INTO futures_probability_scores (
            token_id, scored_at, probability_score, probability_level,
            features_json, weights_version, details_json, score_explain_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            score["token_id"],
            score["scored_at"],
            score["probability_score"],
            score["probability_level"],
            features_json,
            weights_version,
            details_json,
            explain_json,
        ),
    )
    conn.execute(
        """
        INSERT INTO latest_futures_probability_scores (
            token_id, scored_at, probability_score, probability_level,
            features_json, weights_version, details_json, score_explain_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(token_id) DO UPDATE SET
            scored_at = excluded.scored_at,
            probability_score = excluded.probability_score,
            probability_level = excluded.probability_level,
            features_json = excluded.features_json,
            weights_version = excluded.weights_version,
            details_json = excluded.details_json,
            score_explain_json = excluded.score_explain_json
        """,
        (
            score["token_id"],
            score["scored_at"],
            score["probability_score"],
            score["probability_level"],
            features_json,
            weights_version,
            details_json,
            explain_json,
        ),
    )


def get_latest_futures_probability_scores(
    conn: sqlite3.Connection, *, limit: int = 500
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT fps.*, t.symbol, t.alpha_id, t.tier, t.tier_locked,
               t.collect_interval_minutes, t.listing_time,
               s.volume_24h, s.holders, s.price, s.captured_at AS snapshot_captured_at
        FROM latest_futures_probability_scores fps
        JOIN tokens t ON t.id = fps.token_id
        JOIN snapshots s ON s.token_id = fps.token_id
        JOIN (
            SELECT token_id, MAX(captured_at) AS max_captured_at
            FROM snapshots GROUP BY token_id
        ) latest ON latest.token_id = s.token_id
               AND latest.max_captured_at = s.captured_at
        WHERE t.is_stock = 0 AND (t.offline = 0 OR t.is_manual = 1)
          AND s.has_futures = 0
        ORDER BY fps.probability_score DESC, t.symbol ASC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["token_id"] = item.get("token_id") or row["token_id"]
        for key in ("features_json", "weights_json", "details_json", "score_explain_json"):
            raw = item.pop(key, None)
            if raw:
                try:
                    parsed = json.loads(raw)
                    item[key.replace("_json", "")] = parsed
                    if key == "features_json" and isinstance(parsed, dict):
                        for fk, fv in parsed.items():
                            if fk not in item:
                                item[fk] = fv
                except json.JSONDecodeError:
                    item[key.replace("_json", "")] = raw
        item["captured_at"] = item.get("scored_at")
        result.append(item)
    return result


def get_futures_probability_history(
    conn: sqlite3.Connection, token_id: int, limit: int = 50
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM futures_probability_scores
        WHERE token_id = ?
        ORDER BY scored_at DESC
        LIMIT ?
        """,
        (token_id, limit),
    ).fetchall()

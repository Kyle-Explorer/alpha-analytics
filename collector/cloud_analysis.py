"""Process the latest completed snapshot of each changed token outside the writer queue."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from collector.cloud_cycle import LAST_CAPTURE, LAST_REPAIR, report
from collector.heartbeat import ping
from db.models import get_db, load_config
from db.timezone import now_datetime, now_iso, parse_ts
from events.detect_changes import detect_from_history
from scorer.harvest_score import can_score_harvest, compute_harvest_score
from scorer.futures_probability import score_futures_probability

ANALYZED = "cloud_analyzed_capture_at"
LAST_FP = "cloud_fp_success_at"


def analyze_changed(db, config) -> int:
    with db.connect() as conn:
        through = max(db.get_meta(conn, LAST_CAPTURE) or "", db.get_meta(conn, LAST_REPAIR) or "")
        after = db.get_meta(conn, ANALYZED) or ""
        if not through or through <= after:
            return 0
        # Initially ignore old migrated timestamps outside the analysis window.
        cutoff = (parse_ts(through) - timedelta(days=7)).isoformat()
        tokens = [
            t for t in db.get_tokens(conn)
            if max(after, cutoff) < (t["last_collected_at"] or "") <= through
        ]
        strategy = config.get("strategy", {})
        scored_at = now_iso()
        count = 0
        for start in range(0, len(tokens), 10):
            batch = tokens[start:start + 10]
            ids = [t["id"] for t in batch]
            history = defaultdict(list)
            # One shared history for both models, bounded by the completed cycle.
            rows = conn.execute(
                f"""
                SELECT * FROM snapshots
                WHERE token_id IN ({','.join('?' * len(ids))})
                  AND captured_at >= ? AND captured_at <= ?
                ORDER BY token_id, captured_at
                """,
                (*ids, cutoff, through),
            ).fetchall()
            for row in rows:
                history[row["token_id"]].append(dict(row))
            for token in batch:
                tid = token["id"]
                week = history[tid]
                if not week:
                    raise RuntimeError(f"Missing completed snapshot for token {tid}")
                latest = week[-1]
                previous = week[-2] if len(week) > 1 else conn.execute(
                    "SELECT * FROM snapshots WHERE token_id = ? AND captured_at < ? "
                    "ORDER BY captured_at DESC LIMIT 1", (tid, latest["captured_at"]),
                ).fetchone()
                if previous:
                    detect_from_history(db, conn, token, strategy, latest, previous, week)
                if token["offline"] and not token["is_manual"]:
                    continue
                if not can_score_harvest(latest):
                    continue
                score = compute_harvest_score(latest, week, strategy)
                db.upsert_harvest_score(conn, dict(score, token_id=tid, scored_at=scored_at))
                count += 1
        db.set_meta(conn, ANALYZED, through)
    return count


def main():
    config = load_config()
    db = get_db(config)
    with db.collection_cycle():
        scored = analyze_changed(db, config)
        report(f"Updated {scored} harvest scores.")
        with db.connect() as conn:
            last_fp = parse_ts(db.get_meta(conn, LAST_FP))
        # FP ranks the whole universe, so never compute it on a partial cohort.
        if not last_fp or now_datetime() - last_fp >= timedelta(hours=6):
            count = score_futures_probability()
            with db.connect() as conn:
                db.set_meta(conn, LAST_FP, now_iso())
            report(f"Updated {count} futures probability scores.")
    if scored:
        ping("ANALYSIS")


if __name__ == "__main__":
    main()

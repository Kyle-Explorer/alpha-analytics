from __future__ import annotations

import sys
import traceback
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.alerts import send_email_alert
from dashboard.analysis_navigation import build_analysis_jump_url
from db.models import get_db, load_config
from db.repositories import notes as notes_repo
from db.timezone import now_datetime, now_iso, parse_ts
from notes.reminder_parser import (
    KIND_FUTURES_LISTED,
    KIND_METRIC_CHANGE,
    KIND_PRICE,
    KIND_SCHEDULED,
    format_condition_summary,
)


def note_reminders_config(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("note_reminders") or {}


def _hours_since(ts: str | None) -> float | None:
    dt = parse_ts(ts) if ts else None
    if not dt:
        return None
    return (now_datetime() - dt).total_seconds() / 3600.0


def _compare_threshold(current: float, operator: str, threshold: float) -> bool:
    if operator == "lte":
        return current <= threshold
    if operator == "gte":
        return current >= threshold
    if operator == "change_lte":
        return current <= threshold
    if operator == "change_gte":
        return current >= threshold
    if operator == "change_abs_gte":
        return abs(current) >= threshold
    return False


def evaluate_reminder_condition(
    conn,
    reminder: dict[str, Any],
) -> dict[str, Any] | None:
    """Return trigger details if condition met, else None."""
    condition = reminder.get("condition") or {}
    token_id = int(reminder["token_id"])
    kind = condition.get("kind")

    if kind == KIND_PRICE:
        latest = notes_repo.get_latest_metric(conn, token_id, "price")
        if not latest or latest["value"] is None:
            return None
        current = float(latest["value"])
        threshold = float(condition["threshold"])
        operator = condition["operator"]
        if not _compare_threshold(current, operator, threshold):
            return None
        return {
            "current_value": current,
            "baseline_value": None,
            "delta_value": None,
            "captured_at": latest["captured_at"],
            "summary": format_condition_summary(condition),
        }

    if kind == KIND_METRIC_CHANGE:
        metric = condition["metric"]
        window_minutes = int(condition.get("window_minutes", 120))
        latest = notes_repo.get_latest_metric(conn, token_id, metric)
        if not latest or latest["value"] is None:
            return None
        latest_at = latest["captured_at"]
        dt = parse_ts(latest_at)
        if dt is None:
            return None
        cutoff = (dt - timedelta(minutes=window_minutes)).replace(microsecond=0).isoformat()
        baseline = notes_repo.get_metric_at_or_before(conn, token_id, metric, cutoff)
        if not baseline or baseline["value"] is None:
            return None
        current = float(latest["value"])
        base = float(baseline["value"])
        delta = round(current - base, 6)
        operator = condition["operator"]
        threshold = float(condition["threshold"])
        if not _compare_threshold(delta, operator, threshold):
            return None
        return {
            "current_value": current,
            "baseline_value": base,
            "delta_value": delta,
            "captured_at": latest_at,
            "baseline_at": baseline["captured_at"],
            "summary": format_condition_summary(condition),
        }

    if kind == KIND_SCHEDULED:
        scheduled_at = condition.get("scheduled_at")
        if not scheduled_at:
            return None
        target = parse_ts(scheduled_at)
        if target is None:
            return None
        if now_datetime() < target:
            return None
        return {
            "current_value": None,
            "baseline_value": None,
            "delta_value": None,
            "scheduled_at": scheduled_at,
            "summary": format_condition_summary(condition),
        }

    if kind == KIND_FUTURES_LISTED:
        listed_at = _futures_listed_after(
            conn,
            token_id,
            since_iso=str(reminder.get("created_at") or ""),
        )
        if not listed_at:
            return None
        return {
            "current_value": 1,
            "baseline_value": 0,
            "delta_value": None,
            "captured_at": listed_at,
            "summary": format_condition_summary(condition),
        }

    return None


def _futures_listed_after(conn, token_id: int, *, since_iso: str) -> str | None:
    """Return listing time if futures appeared after the reminder was created."""
    if since_iso:
        event = conn.execute(
            """
            SELECT event_time FROM events
            WHERE token_id = ? AND event_type = 'futures_listed' AND event_time >= ?
            ORDER BY event_time DESC
            LIMIT 1
            """,
            (token_id, since_iso),
        ).fetchone()
        if event and event["event_time"]:
            return str(event["event_time"])

        token_row = conn.execute(
            "SELECT futures_listed_at FROM tokens WHERE id = ?",
            (token_id,),
        ).fetchone()
        listed_at = token_row["futures_listed_at"] if token_row else None
        listed_dt = parse_ts(listed_at) if listed_at else None
        since_dt = parse_ts(since_iso)
        if listed_dt and since_dt and listed_dt >= since_dt:
            return str(listed_at)

    latest = conn.execute(
        """
        SELECT has_futures, captured_at FROM snapshots
        WHERE token_id = ?
        ORDER BY captured_at DESC
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    if not latest or int(latest["has_futures"] or 0) != 1:
        return None

    if since_iso:
        prior = conn.execute(
            """
            SELECT has_futures FROM snapshots
            WHERE token_id = ? AND captured_at <= ?
            ORDER BY captured_at DESC
            LIMIT 1
            """,
            (token_id, since_iso),
        ).fetchone()
        if prior is not None and int(prior["has_futures"] or 0) == 1:
            return None
        if prior is not None:
            return str(latest["captured_at"])

    ever_unlisted = conn.execute(
        """
        SELECT 1 FROM snapshots
        WHERE token_id = ? AND COALESCE(has_futures, 0) = 0
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    if ever_unlisted:
        return str(latest["captured_at"])
    return None


def _in_cooldown(reminder: dict[str, Any]) -> bool:
    cooldown = float(reminder.get("cooldown_hours") or 0)
    if cooldown <= 0:
        return False
    age = _hours_since(reminder.get("last_triggered_at"))
    return age is not None and age < cooldown


def _build_email_body(
    config: dict[str, Any],
    reminder: dict[str, Any],
    trigger: dict[str, Any],
) -> str:
    symbol = reminder.get("symbol") or f"token#{reminder['token_id']}"
    note_body = reminder.get("note_body") or "—"
    dashboard_url = (
        note_reminders_config(config).get("dashboard_url")
        or config.get("away_snapshot_report", {}).get("dashboard_url")
        or "http://localhost:8501"
    )
    jump = build_analysis_jump_url(int(reminder["token_id"]), symbol)
    link = urljoin(dashboard_url.rstrip("/") + "/", jump.lstrip("/"))

    lines = [
        f"代币：{symbol}",
        f"提醒：{reminder.get('label') or trigger.get('summary')}",
        f"条件：{trigger.get('summary')}",
        f"原始笔记：{note_body}",
    ]
    if trigger.get("current_value") is not None:
        lines.append(f"当前值：{trigger['current_value']}")
    if trigger.get("baseline_value") is not None:
        lines.append(f"基准值：{trigger['baseline_value']}")
    if trigger.get("delta_value") is not None:
        lines.append(f"变化：{trigger['delta_value']}")
    if trigger.get("captured_at"):
        lines.append(f"快照时间：{trigger['captured_at']}")
    if reminder.get("condition", {}).get("kind") == KIND_FUTURES_LISTED:
        lines.append("事件：已上 Binance 合约")
    lines.extend(["", f"单币分析：{link}", "", f"触发时间：{now_iso()}"])
    return "\n".join(lines)


def evaluate_note_reminders(config_path: Path | None = None) -> dict[str, int]:
    config = load_config(config_path)
    cfg = note_reminders_config(config)
    if not cfg.get("enabled", True):
        return {"checked": 0, "triggered": 0, "emailed": 0}

    max_emails = int(cfg.get("max_emails_per_cycle", 20))
    db = get_db(config)
    checked = 0
    triggered = 0
    emailed = 0

    with db.connect() as conn:
        reminders = notes_repo.get_active_reminders(conn)

    for reminder in reminders:
        if emailed >= max_emails:
            break
        if _in_cooldown(reminder):
            continue
        checked += 1
        with db.connect() as conn:
            trigger = evaluate_reminder_condition(conn, reminder)
            if trigger is None:
                continue
            triggered += 1
            symbol = reminder.get("symbol") or f"token#{reminder['token_id']}"
            subject = f"[Alpha Analytics] {symbol} 笔记提醒：{reminder.get('label') or trigger.get('summary')}"
            body = _build_email_body(config, reminder, trigger)
            sent = send_email_alert(config, subject, body)
            if sent:
                emailed += 1
            notes_repo.insert_reminder_event(
                conn,
                reminder_id=int(reminder["id"]),
                token_id=int(reminder["token_id"]),
                current_value=trigger.get("current_value"),
                baseline_value=trigger.get("baseline_value"),
                delta_value=trigger.get("delta_value"),
                email_sent=sent,
                details=trigger,
            )
            notes_repo.mark_reminder_triggered(conn, int(reminder["id"]))
            if reminder.get("trigger_mode") == notes_repo.TRIGGER_MODE_ONCE:
                notes_repo.set_reminder_status(
                    conn, int(reminder["id"]), notes_repo.REMINDER_STATUS_COMPLETED
                )

    return {"checked": checked, "triggered": triggered, "emailed": emailed}


def run_note_reminders_safe(config_path: Path | None = None) -> None:
    try:
        stats = evaluate_note_reminders(config_path)
        if stats["triggered"]:
            print(
                f"[note_reminders] checked={stats['checked']} "
                f"triggered={stats['triggered']} emailed={stats['emailed']}"
            )
    except Exception as exc:
        print(f"[note_reminders] Evaluation failed: {exc}", file=sys.stderr)
        traceback.print_exc()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Evaluate token note reminders")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    stats = evaluate_note_reminders(args.config)
    print(stats)


if __name__ == "__main__":
    main()

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

APP_TZ = timezone(timedelta(hours=8))
TIMESTAMP_MIGRATION_META_KEY = "timestamps_migrated_to_utc8_v1"


def now_datetime() -> datetime:
    return datetime.now(APP_TZ)


def now_iso() -> str:
    return now_datetime().replace(microsecond=0).isoformat()


def utc_now_iso() -> str:
    """Backward-compatible alias; all timestamps use UTC+8."""
    return now_iso()


def _is_missing_ts(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        text = value.strip().lower()
        return text in {"", "nan", "none", "nat", "-", "—"}
    return False


def parse_ts(ts: Any) -> datetime | None:
    if _is_missing_ts(ts):
        return None
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=APP_TZ)
        return ts.astimezone(APP_TZ)
    if isinstance(ts, pd.Timestamp):
        dt = ts.to_pydatetime()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=APP_TZ)
        return dt.astimezone(APP_TZ)
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return None
    if not isinstance(ts, str):
        ts = str(ts)
    text = ts.strip().replace("Z", "+00:00")
    if not text or text.lower() in {"nan", "none", "nat", "-", "—"}:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = pd.to_datetime(text, errors="coerce")
        except (TypeError, ValueError):
            return None
        if parsed is None or pd.isna(parsed):
            return None
        if isinstance(parsed, pd.Timestamp):
            dt = parsed.to_pydatetime()
        else:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=APP_TZ)
    return dt.astimezone(APP_TZ)


def cutoff_iso(*, hours: int = 0, days: int = 0) -> str:
    return (now_datetime() - timedelta(hours=hours, days=days)).replace(microsecond=0).isoformat()


def has_utc_offset(ts: str) -> bool:
    if not isinstance(ts, str):
        return False
    text = ts.strip()
    return text.endswith("Z") or "+00:00" in text or text.endswith("-00:00")


def migrate_timestamp_to_app_tz(ts: str | None) -> str | None:
    """Convert explicit UTC (+00:00/Z) to UTC+8. Naive strings are left unchanged."""
    if not ts or not isinstance(ts, str) or not has_utc_offset(ts):
        return ts
    dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    return dt.astimezone(APP_TZ).replace(microsecond=0).isoformat()


def format_display_ts(ts: Any) -> str:
    try:
        dt = parse_ts(ts)
    except (TypeError, ValueError, AttributeError):
        return "—"
    if dt is None:
        return "—"
    return dt.strftime("%Y-%m-%d %H:%M:%S")

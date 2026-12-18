from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from collector.tier_manager import tier_interval_hours, token_collect_interval_minutes
from db.timezone import APP_TZ, now_datetime, parse_ts

SNAPSHOT_SOURCE_LIVE = "live"
SNAPSHOT_SOURCE_KLINE = "kline_backfill"

GAP_MULTIPLIER = 2.0
KLINE_INTERVAL_MS = {
    "15m": 15 * 60 * 1000,
    "30m": 30 * 60 * 1000,
    "1h": 60 * 60 * 1000,
}


def collection_period_minutes(token_row, config: dict[str, Any]) -> int | None:
    """Expected collection cadence for a token from its tier settings."""
    tier = int(token_row["tier"] if token_row["tier"] is not None else 1)
    if tier >= 10:
        return None
    if tier == 0:
        minutes = token_collect_interval_minutes(token_row, config)
        return int(minutes) if minutes and minutes > 0 else None
    hours = tier_interval_hours(config, tier)
    if hours is None or hours <= 0:
        return None
    return max(1, int(round(float(hours) * 60)))


def kline_interval_for_period(period_minutes: int) -> str:
    """Kline granularity no coarser than the collection period."""
    if period_minutes <= 30:
        return "15m"
    return "1h"


def kline_step_for_period(period_minutes: int, kline_interval: str) -> int:
    """How many kline bars between collection slots when kline is finer than period."""
    kline_minutes = KLINE_INTERVAL_MS[kline_interval] // (60 * 1000)
    if period_minutes <= kline_minutes:
        return 1
    return max(1, period_minutes // kline_minutes)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def find_collection_gaps(
    snapshot_times: list[str],
    *,
    period_minutes: int,
    now: datetime | None = None,
    since: datetime | None = None,
    gap_multiplier: float = GAP_MULTIPLIER,
) -> list[tuple[str, str]]:
    """Return (gap_start_iso, gap_end_iso) where interval exceeds gap_multiplier * period."""
    if period_minutes <= 0:
        return []
    now = now or now_datetime()
    threshold = timedelta(minutes=period_minutes * gap_multiplier)

    parsed: list[datetime] = []
    for raw in snapshot_times:
        dt = parse_ts(raw)
        if dt is None:
            continue
        if since is not None and dt < since:
            continue
        parsed.append(dt)
    parsed.sort()

    if since is not None:
        parsed = [dt for dt in parsed if dt >= since]

    gaps: list[tuple[str, str]] = []
    if not parsed:
        return gaps

    for prev, nxt in zip(parsed, parsed[1:]):
        if nxt - prev > threshold:
            gaps.append((_iso(prev), _iso(nxt)))

    last = parsed[-1]
    if now - last > threshold:
        gaps.append((_iso(last), _iso(now)))

    return gaps


def generate_backfill_slots(
    gap_start_iso: str,
    gap_end_iso: str,
    *,
    period_minutes: int,
    existing_times: set[str],
) -> list[str]:
    """Aligned slot timestamps strictly inside (gap_start, gap_end)."""
    start = parse_ts(gap_start_iso)
    end = parse_ts(gap_end_iso)
    if start is None or end is None or period_minutes <= 0:
        return []
    step = timedelta(minutes=period_minutes)
    slot = start + step
    out: list[str] = []
    while slot < end:
        iso = _iso(slot)
        if iso not in existing_times:
            out.append(iso)
        slot += step
    return out


def build_kline_close_index(
    klines: list[list[Any]],
    *,
    interval: str,
) -> dict[int, float]:
    """Map kline open_time ms -> close price."""
    out: dict[int, float] = {}
    for row in klines:
        if len(row) < 5:
            continue
        try:
            open_ms = int(row[0])
            close = float(row[4])
        except (TypeError, ValueError):
            continue
        out[open_ms] = close
    if not out:
        return out
    # Ensure sorted access for lookup
    return dict(sorted(out.items()))


def price_for_slot(
    kline_closes: dict[int, float],
    slot_iso: str,
    *,
    kline_interval: str,
    period_minutes: int,
) -> float | None:
    """Close of the kline bar covering slot time (or Nth bar for coarse periods)."""
    slot = parse_ts(slot_iso)
    if slot is None or not kline_closes:
        return None
    slot_ms = int(slot.timestamp() * 1000)
    interval_ms = KLINE_INTERVAL_MS[kline_interval]
    step = kline_step_for_period(period_minutes, kline_interval)

    keys = sorted(kline_closes.keys())
    # Bar whose [open, open+interval) contains slot, walking back `step` bars if needed.
    candidate: int | None = None
    for open_ms in keys:
        if open_ms <= slot_ms < open_ms + interval_ms:
            candidate = open_ms
            break
        if open_ms > slot_ms:
            break
    if candidate is None:
        # Use last bar at or before slot
        prior = [k for k in keys if k <= slot_ms]
        if not prior:
            return None
        candidate = prior[-1]

    idx = keys.index(candidate)
    pick = max(0, idx - (step - 1))
    return kline_closes.get(keys[pick])


def funding_interval_hours(prev_ms: int | None, funding_ms: int) -> int:
    if prev_ms is None:
        return 8
    hours = round((funding_ms - prev_ms) / (3600 * 1000))
    if hours in (1, 2, 4, 8):
        return hours
    if 0 < hours <= 2:
        return 1
    if hours <= 4:
        return 4
    return 8


def funding_timestamps_in_range(
    funding_rows: list[dict[str, Any]],
    *,
    start_ms: int,
    end_ms: int,
) -> list[tuple[str, float, int]]:
    """(captured_at_iso, last_funding_rate, funding_interval_hours) inside range."""
    parsed: list[tuple[int, float]] = []
    for row in funding_rows:
        raw_time = row.get("fundingTime")
        raw_rate = row.get("fundingRate")
        if raw_time in (None, "") or raw_rate in (None, ""):
            continue
        try:
            parsed.append((int(raw_time), float(raw_rate)))
        except (TypeError, ValueError):
            continue
    parsed.sort(key=lambda x: x[0])

    out: list[tuple[str, float, int]] = []
    prev_ms: int | None = None
    for funding_ms, rate in parsed:
        if funding_ms < start_ms or funding_ms > end_ms:
            prev_ms = funding_ms
            continue
        dt = datetime.fromtimestamp(funding_ms / 1000, tz=APP_TZ).replace(microsecond=0)
        interval_h = funding_interval_hours(prev_ms, funding_ms)
        out.append((dt.isoformat(), rate, interval_h))
        prev_ms = funding_ms
    return out

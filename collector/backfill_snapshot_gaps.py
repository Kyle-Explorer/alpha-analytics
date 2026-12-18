#!/usr/bin/env python3
"""Manual backfill of snapshot price gaps using klines at tier collection cadence."""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.backfill_gap_math import (
    build_kline_close_index,
    collection_period_minutes,
    find_collection_gaps,
    funding_timestamps_in_range,
    generate_backfill_slots,
    kline_interval_for_period,
    price_for_slot,
)
from collector.client import BinanceClient
from collector.log import get_logger
from db.models import get_db, load_config
from db.repositories import snapshots as snapshot_repo
from db.repositories import tokens as token_repo
from db.timezone import now_datetime, parse_ts

logger = get_logger("backfill_snapshot_gaps")

DEFAULT_SINCE_HOURS = 7 * 24


def _resolve_spot_pair(token_row) -> str | None:
    pair = (token_row["spot_pair"] or "").strip().upper()
    return pair or None


def _token_has_futures(token_row, conn, client: BinanceClient) -> bool:
    snap = conn.execute(
        """
        SELECT has_futures FROM snapshots
        WHERE token_id = ? AND has_futures = 1
        ORDER BY captured_at DESC LIMIT 1
        """,
        (int(token_row["id"]),),
    ).fetchone()
    if snap:
        return True
    sym = (token_row["symbol"] or "").upper()
    if not sym:
        return False
    loaded = client.has_futures(sym)
    return loaded is True


def _fetch_klines_for_token(
    client: BinanceClient,
    token_row,
    *,
    interval: str,
    start_ms: int,
    end_ms: int,
) -> tuple[list[list[Any]], str]:
    """Return (klines, source_label)."""
    spot_pair = _resolve_spot_pair(token_row)
    is_spot_only = int(token_row["is_spot_only"] or 0) == 1
    graduated = int(token_row["graduated_spot"] or 0) == 1

    if spot_pair and (is_spot_only or graduated):
        try:
            klines = client.fetch_spot_klines_range(
                spot_pair,
                interval=interval,
                start_time_ms=start_ms,
                end_time_ms=end_ms,
            )
            if klines:
                return klines, f"spot:{spot_pair}"
        except Exception as exc:
            logger.debug("Spot klines failed %s: %s", spot_pair, exc)

    alpha_id = (token_row["alpha_id"] or "").strip()
    if alpha_id and not is_spot_only:
        try:
            klines = client.fetch_klines_range(
                alpha_id,
                interval=interval,
                start_time_ms=start_ms,
                end_time_ms=end_ms,
            )
            if klines:
                return klines, f"alpha:{alpha_id}"
        except Exception as exc:
            logger.debug("Alpha klines failed %s: %s", alpha_id, exc)

    sym = (token_row["symbol"] or "").upper()
    if sym and client.has_futures(sym):
        try:
            klines = client.fetch_futures_klines_range(
                sym,
                interval=interval,
                start_time_ms=start_ms,
                end_time_ms=end_ms,
            )
            if klines:
                return klines, f"futures:{sym}USDT"
        except Exception as exc:
            logger.debug("Futures klines failed %s: %s", sym, exc)

    if spot_pair:
        try:
            klines = client.fetch_spot_klines_range(
                spot_pair,
                interval=interval,
                start_time_ms=start_ms,
                end_time_ms=end_ms,
            )
            if klines:
                return klines, f"spot:{spot_pair}"
        except Exception as exc:
            logger.debug("Spot fallback klines failed %s: %s", spot_pair, exc)

    return [], "none"


def _snapshot_times(conn, token_id: int, since_iso: str) -> list[str]:
    rows = conn.execute(
        """
        SELECT captured_at FROM snapshots
        WHERE token_id = ? AND captured_at >= ?
        ORDER BY captured_at ASC
        """,
        (token_id, since_iso),
    ).fetchall()
    return [str(r["captured_at"]) for r in rows]


def _all_snapshot_times_set(conn, token_id: int) -> set[str]:
    rows = conn.execute(
        "SELECT captured_at FROM snapshots WHERE token_id = ?",
        (token_id,),
    ).fetchall()
    return {str(r["captured_at"]) for r in rows}


def backfill_token_gaps(
    conn,
    client: BinanceClient,
    token_row,
    config: dict[str, Any],
    *,
    since: datetime,
    now: datetime,
    dry_run: bool,
) -> dict[str, Any]:
    token_id = int(token_row["id"])
    symbol = token_row["symbol"] or "?"
    period = collection_period_minutes(token_row, config)
    stats: dict[str, Any] = {
        "symbol": symbol,
        "token_id": token_id,
        "gaps": 0,
        "price_slots": 0,
        "price_inserted": 0,
        "funding_points": 0,
        "funding_merged": 0,
        "kline_source": None,
        "skipped": False,
    }
    if period is None:
        stats["skipped"] = True
        stats["reason"] = "tier_archived_or_no_period"
        return stats

    since_iso = since.replace(microsecond=0).isoformat()
    times = _snapshot_times(conn, token_id, since_iso)
    if not times:
        stats["skipped"] = True
        stats["reason"] = "no_snapshots_in_window"
        return stats

    gaps = find_collection_gaps(
        times,
        period_minutes=period,
        now=now,
        since=since,
    )
    if not gaps:
        stats["skipped"] = True
        stats["reason"] = "no_gaps"
        return stats

    stats["gaps"] = len(gaps)
    existing = _all_snapshot_times_set(conn, token_id)
    all_slots: list[str] = []
    for gap_start, gap_end in gaps:
        all_slots.extend(
            generate_backfill_slots(
                gap_start,
                gap_end,
                period_minutes=period,
                existing_times=existing,
            )
        )
    stats["price_slots"] = len(all_slots)
    if not all_slots and not gaps:
        return stats

    if all_slots:
        first_slot = parse_ts(all_slots[0])
        last_slot = parse_ts(all_slots[-1])
        if first_slot and last_slot:
            start_ms = int(first_slot.timestamp() * 1000) - 3600_000
            end_ms = int(last_slot.timestamp() * 1000) + 3600_000
        else:
            start_ms = int(since.timestamp() * 1000)
            end_ms = int(now.timestamp() * 1000)
    else:
        start_ms = int(since.timestamp() * 1000)
        end_ms = int(now.timestamp() * 1000)

    kline_interval = kline_interval_for_period(period)
    klines: list[list[Any]] = []
    kline_source = "none"
    if all_slots:
        klines, kline_source = _fetch_klines_for_token(
            client,
            token_row,
            interval=kline_interval,
            start_ms=start_ms,
            end_ms=end_ms,
        )
        stats["kline_source"] = kline_source

    close_index = build_kline_close_index(klines, interval=kline_interval)

    if dry_run:
        priced = sum(
            1
            for slot in all_slots
            if price_for_slot(
                close_index,
                slot,
                kline_interval=kline_interval,
                period_minutes=period,
            )
            is not None
        )
        stats["price_would_insert"] = priced
        if _token_has_futures(token_row, conn, client):
            stats["funding_would_check"] = True
        return stats

    inserted = 0
    for slot in all_slots:
        price = price_for_slot(
            close_index,
            slot,
            kline_interval=kline_interval,
            period_minutes=period,
        )
        if price is None:
            continue
        if snapshot_repo.insert_backfill_snapshot_ignore(
            conn,
            {
                "token_id": token_id,
                "captured_at": slot,
                "price": price,
                "has_futures": 1 if _token_has_futures(token_row, conn, client) else 0,
            },
        ):
            inserted += 1
            existing.add(slot)
    stats["price_inserted"] = inserted

    if int(token_row["is_spot_only"] or 0) == 1 and klines:
        token_repo.upsert_spot_klines(conn, token_id, klines, interval=kline_interval)

    if _token_has_futures(token_row, conn, client):
        sym = (token_row["symbol"] or "").upper()
        gap_start_ms = int(parse_ts(gaps[0][0]).timestamp() * 1000) if gaps else start_ms
        gap_end_ms = int(parse_ts(gaps[-1][1]).timestamp() * 1000) if gaps else end_ms
        try:
            funding_rows = client.fetch_funding_rate_history_range(
                sym,
                start_time_ms=gap_start_ms,
                end_time_ms=gap_end_ms,
            )
        except Exception as exc:
            logger.warning("Funding history failed for %s: %s", symbol, exc)
            funding_rows = []
        funding_points = funding_timestamps_in_range(
            funding_rows,
            start_ms=gap_start_ms,
            end_ms=gap_end_ms,
        )
        stats["funding_points"] = len(funding_points)
        merged = 0
        for captured_at, rate, interval_h in funding_points:
            if snapshot_repo.merge_backfill_funding(
                conn,
                token_id,
                captured_at,
                last_funding_rate=rate,
                funding_interval_hours=interval_h,
            ):
                merged += 1
        stats["funding_merged"] = merged

    return stats


def run_backfill(
    config_path: Path | None = None,
    *,
    token_id: int | None = None,
    since_hours: int = DEFAULT_SINCE_HOURS,
    dry_run: bool = False,
) -> dict[str, Any]:
    config = load_config(config_path)
    db = get_db(config)
    client = BinanceClient(config)
    now = now_datetime()
    since = now - timedelta(hours=int(since_hours))

    summary: dict[str, Any] = {
        "dry_run": dry_run,
        "since_hours": since_hours,
        "tokens_scanned": 0,
        "tokens_with_gaps": 0,
        "price_inserted": 0,
        "funding_merged": 0,
        "details": [],
    }

    try:
        with db.connect() as conn:
            if token_id is not None:
                row = conn.execute("SELECT * FROM tokens WHERE id = ?", (token_id,)).fetchone()
                tokens = [row] if row else []
            else:
                tokens = db.get_collectible_tokens(conn)

            for token_row in tokens:
                summary["tokens_scanned"] += 1
                stats = backfill_token_gaps(
                    conn,
                    client,
                    token_row,
                    config,
                    since=since,
                    now=now,
                    dry_run=dry_run,
                )
                if stats.get("gaps", 0) > 0:
                    summary["tokens_with_gaps"] += 1
                    summary["details"].append(stats)
                summary["price_inserted"] += int(stats.get("price_inserted") or 0)
                summary["funding_merged"] += int(stats.get("funding_merged") or 0)

            if not dry_run:
                conn.commit()
    finally:
        client.close()

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill snapshot price gaps at tier collection cadence (manual only)",
    )
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--token-id", type=int, default=None)
    parser.add_argument(
        "--since-hours",
        type=int,
        default=DEFAULT_SINCE_HOURS,
        help=f"Scan window for gaps (default {DEFAULT_SINCE_HOURS}h = 7 days)",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    summary = run_backfill(
        args.config,
        token_id=args.token_id,
        since_hours=args.since_hours,
        dry_run=args.dry_run,
    )
    mode = "DRY-RUN" if summary["dry_run"] else "APPLY"
    print(
        f"[{mode}] scanned={summary['tokens_scanned']} with_gaps={summary['tokens_with_gaps']} "
        f"price_inserted={summary['price_inserted']} funding_merged={summary['funding_merged']}"
    )
    for item in summary["details"]:
        if item.get("skipped") and item.get("gaps", 0) == 0:
            continue
        print(
            f"  {item['symbol']} gaps={item.get('gaps')} "
            f"slots={item.get('price_slots')} "
            f"inserted={item.get('price_inserted', item.get('price_would_insert', 0))} "
            f"funding={item.get('funding_merged', item.get('funding_points', 0))} "
            f"source={item.get('kline_source') or '-'}"
        )


if __name__ == "__main__":
    main()

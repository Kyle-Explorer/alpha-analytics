from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.alerts import send_email_alert
from collector.binance_announcements import fetch_announcements_in_window
from collector.daily_report_validation import (
    is_plausible_futures_listing_report,
    is_plausible_spot_listing_report,
    purge_invalid_futures_listed_events,
    purge_invalid_spot_listed_events,
)
from db.models import get_db, is_serverless_mode, load_config
from db.timezone import APP_TZ, format_display_ts, now_datetime, now_iso, parse_ts

META_LAST_WINDOW = "daily_report_last_sent_window"

STRATEGY_EVENT_TYPES = (
    "harvest_active",
    "distribution_started",
    "spot_listed",
    "futures_listed",
    "mul_point_boost",
    "control_maintained",
    "tge_started",
    "airdrop_live",
)


def daily_report_config(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("daily_report") or {}


def parse_send_time(text: str) -> tuple[int, int]:
    parts = text.strip().split(":")
    hour = int(parts[0])
    minute = int(parts[1]) if len(parts) > 1 else 0
    return hour, minute


def report_window(
    *,
    end_boundary: datetime | None = None,
    day_boundary_hour: int = 8,
) -> tuple[datetime, datetime]:
    """UTC+8 window: [end_boundary - 1 day, end_boundary) with boundary at day_boundary_hour."""
    if end_boundary is None:
        now = now_datetime()
        end_boundary = now.replace(hour=day_boundary_hour, minute=0, second=0, microsecond=0)
        if now < end_boundary:
            end_boundary -= timedelta(days=1)
    else:
        end_boundary = end_boundary.astimezone(APP_TZ).replace(
            hour=day_boundary_hour, minute=0, second=0, microsecond=0
        )
    start = end_boundary - timedelta(days=1)
    return start, end_boundary


def window_key(start: datetime, end: datetime) -> str:
    return f"{start.isoformat()}|{end.isoformat()}"


def _lines_for_events(
    conn,
    start: datetime,
    end: datetime,
    event_types: set[str],
    limit: int,
) -> list[str]:
    if not event_types:
        return []
    rows = conn.execute(
        """
        SELECT e.event_time, e.title, t.symbol
        FROM events e
        JOIN tokens t ON t.id = e.token_id
        WHERE e.event_type IN ({})
          AND e.event_time >= ? AND e.event_time < ?
        ORDER BY e.event_time DESC
        LIMIT ?
        """.format(",".join("?" * len(event_types))),
        (*event_types, start.isoformat(), end.isoformat(), limit),
    ).fetchall()
    return [f"- {r['symbol']}: {r['title']} ({format_display_ts(r['event_time'])})" for r in rows]


def _lines_for_spot_listed(conn, start: datetime, end: datetime, limit: int) -> list[str]:
    rows = conn.execute(
        """
        SELECT e.event_time, e.title, t.symbol, t.id AS token_id,
               t.is_spot_only, t.source_type
        FROM events e
        JOIN tokens t ON t.id = e.token_id
        WHERE e.event_type = 'spot_listed'
          AND e.event_time >= ? AND e.event_time < ?
        ORDER BY e.event_time DESC
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    lines: list[str] = []
    for row in rows:
        if not is_plausible_spot_listing_report(
            conn,
            token_id=int(row["token_id"]),
            symbol=row["symbol"],
            event_time=row["event_time"],
            is_spot_only=row["is_spot_only"],
            source_type=row["source_type"],
        ):
            continue
        lines.append(
            f"- {row['symbol']}: {row['title']} ({format_display_ts(row['event_time'])})"
        )
        if len(lines) >= limit:
            break
    return lines


def _lines_for_futures_listed(conn, start: datetime, end: datetime, limit: int) -> list[str]:
    rows = conn.execute(
        """
        SELECT e.event_time, e.title, t.symbol, t.id AS token_id, t.is_spot_only
        FROM events e
        JOIN tokens t ON t.id = e.token_id
        WHERE e.event_type = 'futures_listed'
          AND e.event_time >= ? AND e.event_time < ?
        ORDER BY e.event_time DESC
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    lines: list[str] = []
    for row in rows:
        if not is_plausible_futures_listing_report(
            conn,
            token_id=int(row["token_id"]),
            symbol=row["symbol"],
            event_time=row["event_time"],
            is_spot_only=row["is_spot_only"],
        ):
            continue
        lines.append(
            f"- {row['symbol']}: {row['title']} ({format_display_ts(row['event_time'])})"
        )
        if len(lines) >= limit:
            break
    return lines


def _lines_for_new_alpha(conn, start: datetime, end: datetime, limit: int) -> list[str]:
    rows = conn.execute(
        """
        SELECT symbol, alpha_listed_at
        FROM tokens
        WHERE is_stock = 0 AND is_manual = 0
          AND alpha_listed_at IS NOT NULL AND alpha_listed_at != ''
          AND alpha_listed_at >= ? AND alpha_listed_at < ?
        ORDER BY alpha_listed_at DESC
        LIMIT ?
        """,
        (start.isoformat(), end.isoformat(), limit),
    ).fetchall()
    return [
        f"- {r['symbol']}: Alpha 新上线 {format_display_ts(r['alpha_listed_at'])}"
        for r in rows
    ]


def _latest_snapshots(conn) -> list:
    return conn.execute(
        """
        SELECT t.id AS token_id, t.symbol, t.is_manual, t.offline,
               s.price, s.percent_change_24h, s.volume_24h, s.market_cap,
               s.listing_cex, s.has_futures, s.top10_pct,
               s.funding_rate, s.futures_open_interest,
               s.futures_ls_account_ratio, s.captured_at
        FROM tokens t
        JOIN snapshots s ON s.token_id = t.id
        JOIN (
            SELECT token_id, MAX(captured_at) AS max_captured_at
            FROM snapshots GROUP BY token_id
        ) latest ON latest.token_id = s.token_id
                AND latest.max_captured_at = s.captured_at
        WHERE t.is_stock = 0
        """
    ).fetchall()


def _window_bounds(conn, start: datetime, end: datetime, field: str) -> dict:
    """Positive first/last values per token in one round trip."""
    if field not in {"price", "futures_open_interest"}:
        raise ValueError(field)
    rows = conn.execute(
        f"""
        WITH bounds AS (
            SELECT token_id, MIN(captured_at) AS lo, MAX(captured_at) AS hi
            FROM snapshots WHERE captured_at >= ? AND captured_at < ? AND {field} > 0
            GROUP BY token_id HAVING COUNT(*) >= 2
        )
        SELECT b.token_id, first.{field} AS v0, last.{field} AS v1
        FROM bounds b
        JOIN snapshots first ON first.token_id = b.token_id AND first.captured_at = b.lo
        JOIN snapshots last ON last.token_id = b.token_id AND last.captured_at = b.hi
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    return {r["token_id"]: (float(r["v0"]), float(r["v1"])) for r in rows}


def _market_movers(
    conn,
    *,
    start: datetime,
    end: datetime,
    surge_pct: float,
    crash_pct: float,
    limit: int,
) -> tuple[list[str], list[str]]:
    """24h change from latest snapshot + window change when enough intraday snaps exist."""
    surge: list[tuple[float, str]] = []
    crash: list[tuple[float, str]] = []

    bounds = _window_bounds(conn, start, end, "price")
    rows = _latest_snapshots(conn)
    for row in rows:
        sym = row["symbol"]
        chg24 = row["percent_change_24h"]
        tag = ""
        if int(row["is_manual"] or 0) == 1:
            tag = "·手动"
        elif int(row["listing_cex"] or 0) == 1:
            tag = "·现货"
        elif int(row["offline"] or 0) == 1:
            tag = "·已离Alpha"

        if chg24 is not None:
            pct = float(chg24)
            if pct >= surge_pct:
                surge.append((pct, f"- {sym}{tag}: 24h {pct:+.1f}%"))
            elif pct <= -crash_pct:
                crash.append((abs(pct), f"- {sym}{tag}: 24h {pct:+.1f}%"))

        pair = bounds.get(row["token_id"])
        if pair:
            p0, p1 = pair
            window_chg = (p1 - p0) / p0 * 100
            if window_chg >= surge_pct:
                line = f"- {sym}{tag}: 窗口 {window_chg:+.1f}%"
                if not any(sym in x[1] for x in surge):
                    surge.append((window_chg, line))
            elif window_chg <= -crash_pct:
                line = f"- {sym}{tag}: 窗口 {window_chg:+.1f}%"
                if not any(sym in x[1] for x in crash):
                    crash.append((abs(window_chg), line))

    surge.sort(key=lambda x: -x[0])
    crash.sort(key=lambda x: -x[0])
    seen_s: set[str] = set()
    seen_c: set[str] = set()
    surge_lines: list[str] = []
    crash_lines: list[str] = []
    for _, line in surge:
        if line in seen_s:
            continue
        seen_s.add(line)
        surge_lines.append(line)
        if len(surge_lines) >= limit:
            break
    for _, line in crash:
        if line in seen_c:
            continue
        seen_c.add(line)
        crash_lines.append(line)
        if len(crash_lines) >= limit:
            break
    return surge_lines, crash_lines


def _derivatives_and_strategy(
    conn,
    config: dict[str, Any],
    start: datetime,
    end: datetime,
    limit: int,
) -> list[str]:
    cfg = daily_report_config(config)
    strategy = config.get("strategy") or {}
    extreme_funding = float(strategy.get("funding_extreme_negative_rate", -0.0088))
    oi_surge = float(cfg.get("highlight_oi_change_pct", 30))
    candidates: list[tuple[float, str]] = []

    bounds = _window_bounds(conn, start, end, "futures_open_interest")
    rows = _latest_snapshots(conn)
    for row in rows:
        sym = row["symbol"]
        if row["funding_rate"] is not None and float(row["funding_rate"]) <= extreme_funding:
            fr = float(row["funding_rate"])
            candidates.append(
                (abs(fr) * 10000, f"- {sym}: 极端负费率 {fr * 100:.2f}%")
            )
        ls_acc = row["futures_ls_account_ratio"]
        if ls_acc is not None and (float(ls_acc) >= 2.0 or float(ls_acc) <= 0.5):
            candidates.append(
                (abs(float(ls_acc) - 1) * 20, f"- {sym}: 人数多空比 {float(ls_acc):.2f}")
            )

        pair = bounds.get(row["token_id"])
        if pair:
            oi0, oi1 = pair
            if oi0 > 0:
                oi_chg = (oi1 - oi0) / oi0 * 100
                if abs(oi_chg) >= oi_surge:
                    candidates.append((abs(oi_chg), f"- {sym}: 合约持仓 {oi_chg:+.0f}%"))

    event_rows = conn.execute(
        """
        SELECT t.symbol, e.title, e.event_time
        FROM events e JOIN tokens t ON t.id = e.token_id
        WHERE e.event_type IN ({})
          AND e.event_time >= ? AND e.event_time < ?
        ORDER BY e.event_time DESC
        LIMIT ?
        """.format(",".join("?" * len(STRATEGY_EVENT_TYPES))),
        (*STRATEGY_EVENT_TYPES, start.isoformat(), end.isoformat(), limit * 2),
    ).fetchall()
    for r in event_rows:
        candidates.append((60.0, f"- {r['symbol']}: {r['title']}"))

    candidates.sort(key=lambda x: -x[0])
    seen: set[str] = set()
    lines: list[str] = []
    for _, line in candidates:
        if line in seen:
            continue
        seen.add(line)
        lines.append(line)
        if len(lines) >= limit:
            break
    return lines


def _announcement_lines(config: dict[str, Any], start: datetime, end: datetime, limit: int) -> list[str]:
    cfg = daily_report_config(config)
    if not cfg.get("fetch_binance_announcements", True):
        return []
    page_size = int(cfg.get("announcement_page_size", 50))
    items = fetch_announcements_in_window(
        config, start=start, end=end, page_size=page_size
    )
    lines: list[str] = []
    for item in items[:limit]:
        title = item["title"]
        ts = item.get("time", "")
        url = item.get("url") or ""
        if url:
            lines.append(f"- {title} ({ts})\n  {url}")
        else:
            lines.append(f"- {title} ({ts})")
    return lines


def _review_queue_lines(conn, start: datetime, end: datetime, limit: int) -> list[str]:
    from collector.alpha_spot_graduation import count_pending_reviews, list_pending_reviews
    from db.timezone import parse_ts

    pending_total = count_pending_reviews(conn)
    rows = list_pending_reviews(conn, limit=max(limit, 15))
    lines: list[str] = []
    for row in rows:
        ts = parse_ts(row.get("resolved_at"))
        in_window = bool(ts and start <= ts < end)
        prefix = "【新】" if in_window else ""
        pair = row.get("spot_pair") or "—"
        conf = row.get("confidence") or "—"
        lines.append(
            f"- {prefix}{row.get('symbol')}: {row.get('reason_label') or row.get('reason_type')} "
            f"（现货 {pair}，置信 {conf}）"
        )
        if len(lines) >= limit:
            break
    if pending_total > len(lines):
        lines.append(
            f"（另有积压待确认 {pending_total - len(lines)} 条，见仪表盘「Alpha 离开 → 待确认」）"
        )
    elif pending_total and not lines:
        lines.append(f"（共 {pending_total} 条待确认，见仪表盘「Alpha 离开 → 待确认」）")
    return lines


def build_daily_report_body(
    config: dict[str, Any],
    *,
    start: datetime,
    end: datetime,
) -> str:
    cfg = daily_report_config(config)
    limit = int(cfg.get("max_items_per_section", 5))
    review_limit = int(cfg.get("review_items_limit", 15))
    surge_pct = float(cfg.get("highlight_price_surge_pct", 20))
    crash_pct = float(cfg.get("highlight_price_crash_pct", 20))
    db = get_db(config)

    with db.connect() as conn:
        purge_invalid_spot_listed_events(conn)
        purge_invalid_futures_listed_events(conn)
        review_lines = _review_queue_lines(conn, start, end, review_limit)
        quality_delisted = _lines_for_events(
            conn, start, end, {"alpha_delisted"}, limit
        )
        graduated = _lines_for_events(
            conn, start, end, {"alpha_graduated_spot"}, limit
        )
        new_alpha = _lines_for_new_alpha(conn, start, end, limit)
        spot_listed = _lines_for_spot_listed(conn, start, end, limit)
        futures_listed = _lines_for_futures_listed(conn, start, end, limit)
        surge, crash = _market_movers(
            conn,
            start=start,
            end=end,
            surge_pct=surge_pct,
            crash_pct=crash_pct,
            limit=limit,
        )
        derivatives = _derivatives_and_strategy(conn, config, start, end, limit)
        announcements = _announcement_lines(config, start, end, limit)

    def section(title: str, lines: list[str]) -> str:
        if not lines:
            return f"## {title}\n（无）\n"
        return f"## {title}\n" + "\n".join(lines) + "\n"

    period = f"{start.strftime('%m-%d %H:%M')} ~ {end.strftime('%m-%d %H:%M')} (UTC+8)"
    parts = [
        f"Alpha Analytics 日报 · {period}",
        "",
        section("待你确认（生命周期 / 毕业）", review_lines),
        section("Alpha 质量下架", quality_delisted),
        section("Alpha 毕业上现货", graduated),
        section("新上 Alpha", new_alpha),
        section("Alpha 新上现货", spot_listed),
        section("上合约", futures_listed),
        section("市场暴涨", surge),
        section("市场暴跌", crash),
        section("合约与策略异动", derivatives),
        section("币安公告", announcements),
        f"生成时间：{now_iso()}",
        "操作：打开仪表盘 → Alpha 离开 → 待确认",
    ]
    return "\n".join(parts)


def send_daily_report(
    config_path: Path | None = None,
    *,
    force: bool = False,
    report_date: str | None = None,
) -> bool:
    config = load_config(config_path)
    cfg = daily_report_config(config)
    if not cfg.get("enabled") and not force:
        print("[daily_report] Disabled in config")
        return False

    boundary_hour = int(cfg.get("day_boundary_hour", 8))
    if report_date:
        end_dt = datetime.strptime(report_date, "%Y-%m-%d").replace(tzinfo=APP_TZ)
        start, end = report_window(end_boundary=end_dt, day_boundary_hour=boundary_hour)
    else:
        start, end = report_window(day_boundary_hour=boundary_hour)

    key = window_key(start, end)
    db = get_db(config)
    with db.connect() as conn:
        last = db.get_meta(conn, META_LAST_WINDOW)
    if last == key and not force:
        print(f"[daily_report] Already sent for window {key}")
        return False

    body = build_daily_report_body(config, start=start, end=end)
    subject = f"[Alpha Analytics] 日报 {end.strftime('%Y-%m-%d')}"
    sent = send_email_alert(config, subject, body)
    if sent:
        with db.connect() as conn:
            db.set_meta(conn, META_LAST_WINDOW, key)
        print(f"[daily_report] Sent for window {key}")
    elif is_serverless_mode(config):
        raise RuntimeError("Daily report delivery failed; check SMTP configuration")
    return sent


def should_send_now(config: dict[str, Any]) -> bool:
    cfg = daily_report_config(config)
    if not cfg.get("enabled"):
        return False
    send_h, send_m = parse_send_time(str(cfg.get("send_time", "09:00")))
    now = now_datetime()
    if now.hour != send_h or now.minute != send_m:
        return False
    start, end = report_window(day_boundary_hour=int(cfg.get("day_boundary_hour", 8)))
    db = get_db(config)
    with db.connect() as conn:
        last = db.get_meta(conn, META_LAST_WINDOW)
    return last != window_key(start, end)


def run_scheduler_loop(config_path: Path | None = None) -> None:
    config = load_config(config_path)
    cfg = daily_report_config(config)
    send_time = cfg.get("send_time", "09:00")
    print(f"[daily_report] Scheduler started, send at {send_time} UTC+8 (enabled={cfg.get('enabled')})")
    import time

    while True:
        try:
            if should_send_now(config):
                send_daily_report(config_path)
        except Exception as exc:
            print(f"[daily_report] Error: {exc}", file=sys.stderr)
        time.sleep(60)


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily email report for Alpha Analytics")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--once", action="store_true", help="Send report for latest completed window")
    parser.add_argument("--force", action="store_true", help="Send even if window already sent")
    parser.add_argument("--date", type=str, default=None, help="Report end date YYYY-MM-DD (08:00 boundary)")
    parser.add_argument("--print", dest="print_only", action="store_true", help="Print body without sending")
    args = parser.parse_args()

    if args.print_only:
        config = load_config(args.config)
        boundary_hour = int(daily_report_config(config).get("day_boundary_hour", 8))
        if args.date:
            end_dt = datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=APP_TZ)
            start, end = report_window(end_boundary=end_dt, day_boundary_hour=boundary_hour)
        else:
            start, end = report_window(day_boundary_hour=boundary_hour)
        print(build_daily_report_body(config, start=start, end=end))
        return

    if args.once or args.force or args.date:
        send_daily_report(args.config, force=args.force, report_date=args.date)
    else:
        run_scheduler_loop(args.config)


if __name__ == "__main__":
    main()

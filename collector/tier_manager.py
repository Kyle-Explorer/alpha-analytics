from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from db.timezone import APP_TZ, now_datetime, now_iso, parse_ts

TIER_REDISTRIBUTION_AT_META = "tier_redistribution_at"
TIER_AUTO_REDISTRIBUTION_DONE_META = "tier_auto_redistribution_done_at"
ARCHIVED_TIER = 10
AUTO_TIER_MIN = 2
AUTO_TIER_MAX = 9

TIER_INTERVALS_HOURS: dict[int, float | None] = {
    0: None,
    1: 0.5,
    2: 1,
    3: 2,
    4: 4,
    5: 8,
    6: 24,
    7: 48,
    8: 72,
    9: 168,
    10: None,
}

DEFAULT_TIER0_INTERVAL_MINUTES = 15
LEGACY_TIER0_INTERVAL_MINUTES = 30


def tier_redistribution_interval_days(config: dict[str, Any]) -> int:
    """Days after migration before the one-time 2-9 tier redistribution."""
    return int(config.get("tier_initial_redistribution_days", config.get("tier_redistribution_interval_days", 7)))


def tier1_promote_from_pool(config: dict[str, Any]) -> int:
    raw = config.get("tier_quotas") or {}
    return int(config.get("tier1_promote_from_pool", raw.get("1", 20)))


def alpha_new_token_tier1_days(config: dict[str, Any]) -> int:
    return int(config.get("alpha_new_token_tier1_days", 7))


def tier_quotas(config: dict[str, Any]) -> dict[int, int]:
    """Legacy helper; tier 1 pool size for promotions."""
    return {1: tier1_promote_from_pool(config)}


def tier0_default_interval_minutes(config: dict[str, Any]) -> int:
    tiers_cfg = config.get("tiers") or {}
    tier0 = tiers_cfg.get("0") or tiers_cfg.get('"0"') or {}
    return int(tier0.get("interval_minutes", DEFAULT_TIER0_INTERVAL_MINUTES))


def tier_interval_hours(config: dict[str, Any], tier: int) -> float | None:
    tiers_cfg = config.get("tiers") or {}
    tier_key = str(tier)
    if tier_key in tiers_cfg:
        return tiers_cfg[tier_key].get("interval_hours")
    return TIER_INTERVALS_HOURS.get(tier)


def min_tier_interval_minutes(config: dict[str, Any]) -> int:
    """Smallest configured collection interval across tiers 0-9 (minutes)."""
    minutes: list[int] = [tier0_default_interval_minutes(config)]
    for tier in range(1, ARCHIVED_TIER):
        hours = tier_interval_hours(config, tier)
        if hours is not None and hours > 0:
            minutes.append(max(1, int(round(hours * 60))))
    return max(1, min(minutes))


def scheduler_interval_minutes(config: dict[str, Any]) -> int:
    """Poll interval for the collector scheduler (capped at finest tier interval)."""
    configured = (config.get("collector") or {}).get("scheduler_interval_minutes")
    finest = min_tier_interval_minutes(config)
    if configured is None:
        return finest
    return max(1, min(int(configured), finest))


def _format_tier_interval(config: dict[str, Any], tier: int) -> str:
    if tier == 0:
        return f"每 {tier0_default_interval_minutes(config)} 分钟（可逐币修改）"
    hours = tier_interval_hours(config, tier)
    if hours is None:
        return "不采集"
    if hours < 1:
        return f"每 {int(hours * 60)} 分钟"
    if hours < 24:
        return f"每 {hours:g} 小时" if hours != int(hours) else f"每 {int(hours)} 小时"
    if hours == 24:
        return "每 1 天"
    if hours == 48:
        return "每 2 天"
    if hours == 72:
        return "每 3 天"
    if hours == 168:
        return "每 1 周"
    return f"每 {hours:g} 小时"


def token_collect_interval_minutes(token_row, config: dict[str, Any]) -> int | None:
    tier = token_row["tier"] if token_row["tier"] is not None else 1
    if tier != 0:
        return None
    raw = token_row["collect_interval_minutes"] if "collect_interval_minutes" in token_row.keys() else None
    default = tier0_default_interval_minutes(config)
    if raw is not None and int(raw) > 0:
        stored = int(raw)
        if stored == LEGACY_TIER0_INTERVAL_MINUTES and default != LEGACY_TIER0_INTERVAL_MINUTES:
            return default
        return stored
    return default


def tier_assignment_standards(config: dict[str, Any]) -> list[dict[str, str]]:
    """Human-readable tier rules for dashboard display."""
    promote_n = tier1_promote_from_pool(config)
    redistribute_days = tier_redistribution_interval_days(config)
    tiers_cfg = config.get("tiers") or {}
    top10_min = config.get("strategy", {}).get("top10_min_pct", 95.0)
    spot_limit = spot_collectible_limit(config)

    def label(t: int) -> str:
        return (tiers_cfg.get(str(t)) or {}).get("label", str(t))

    rows: list[dict[str, str]] = []
    for tier in range(ARCHIVED_TIER + 1):
        if tier == 0:
            rows.append(
                {
                    "等级": f"0级 · {label(0)}",
                    "名额": "仅手动添加",
                    "频率": _format_tier_interval(config, 0),
                    "说明": "不参与自动划分；适合超高频重点跟踪",
                }
            )
        elif tier == 1:
            rows.append(
                {
                    "等级": f"1级 · {label(1)}",
                    "名额": f"保留现有 1 级 + 从 2-9 池补入 top {promote_n}",
                    "频率": _format_tier_interval(config, 1),
                    "说明": "最高自动优先级：Watchlist、收割期、合约、高 top10、高评分",
                }
            )
        elif tier == ARCHIVED_TIER:
            rows.append(
                {
                    "等级": f"10级 · {label(10)}",
                    "名额": "手动归档",
                    "频率": "不采集",
                    "说明": f"不参与采集；现货市值排名超出 Top{spot_limit} 自动归档",
                }
            )
        elif tier == 2:
            rows.append(
                {
                    "等级": f"2级 · {label(2)}",
                    "名额": f"迁移后 {redistribute_days} 天首次按优先级均匀划入 2-9 级",
                    "频率": _format_tier_interval(config, 2),
                    "说明": (
                        f"首次自动划分后仅支持手动调整；"
                        f"现货市值 Top{spot_limit}（除 Top20 锁定 1 级外）"
                    ),
                }
            )
        else:
            rows.append(
                {
                    "等级": f"{tier}级 · {label(tier)}",
                    "名额": f"迁移后 {redistribute_days} 天首次按优先级均匀划入 2-9 级",
                    "频率": _format_tier_interval(config, tier),
                    "说明": "首次自动划分后仅支持手动调整",
                }
            )
    rows.append(
        {
            "等级": "自动排序依据",
            "名额": "—",
            "频率": f"迁移后 {redistribute_days} 天一次性划分",
            "说明": (
                f"对未锁定且非 0/10 级的 Alpha 代币按优先级分数排序："
                f"Watchlist +1000；收割期 +500（top10≥{top10_min}% 再 +200）；"
                f"积累期 +300（高 top10 +100）；出货期 +50；"
                f"有合约 +150；harvest_score×2；top10×3。"
                f"首 {redistribute_days} 天保持迁移后等级不变；划分一次后仅在「采集等级管理」手动调整。"
            ),
        }
    )
    return rows


SPOT_TIER_BOOTSTRAP_UNTIL_META = "spot_tier_bootstrap_until"


def spot_universe_tier_cfg(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("spot_universe") or {}


def spot_tier_bootstrap_days(config: dict[str, Any]) -> int:
    return int(spot_universe_tier_cfg(config).get("tier_bootstrap_days", 7))


def spot_top_tier_locked_count(config: dict[str, Any]) -> int:
    return int(spot_universe_tier_cfg(config).get("top_tier_locked_count", 20))


def spot_collectible_limit(config: dict[str, Any]) -> int:
    cfg = spot_universe_tier_cfg(config)
    raw = cfg.get("collectible_limit")
    if raw is not None:
        return int(raw)
    return int(cfg.get("market_cap_rank_limit", 200))


def spot_auto_archive_excess(config: dict[str, Any]) -> bool:
    """When false, excess spot-only tokens stay collectible (tier 3) instead of archive."""
    return bool(spot_universe_tier_cfg(config).get("auto_archive_excess", False))


def is_spot_collectible(
    market_cap_rank: int | None,
    source_kind: str | None = None,
    *,
    collectible_limit: int = 200,
) -> bool:
    """Whether a spot-only token stays in the collectible pool (not archived)."""
    if market_cap_rank is not None:
        return int(market_cap_rank) <= collectible_limit
    return source_kind == "market_cap_top200"


def spot_tier_bootstrap_until(conn, db) -> datetime | None:
    raw = db.get_meta(conn, SPOT_TIER_BOOTSTRAP_UNTIL_META)
    return parse_ts(raw) if raw else None


def steady_tier_for_spot_universe(
    market_cap_rank: int | None,
    source_kind: str | None = None,
    *,
    top_locked: int = 20,
    collectible_limit: int = 200,
    auto_archive_excess: bool = False,
) -> int:
    """Post-bootstrap spot tiers: top N → tier1, top collectible_limit → tier2, else archive or tier3."""
    excess_tier = ARCHIVED_TIER if auto_archive_excess else 3
    if not is_spot_collectible(
        market_cap_rank,
        source_kind,
        collectible_limit=collectible_limit,
    ):
        return excess_tier
    if market_cap_rank is not None:
        rank = int(market_cap_rank)
        if rank <= top_locked:
            return 1
        if rank <= collectible_limit:
            return 2
    if source_kind == "market_cap_top200":
        return 2
    return excess_tier


def default_tier_for_spot_universe(
    market_cap_rank: int | None,
    source_kind: str | None = None,
    *,
    collectible_limit: int = 200,
    auto_archive_excess: bool = False,
) -> int:
    """Legacy alias for steady-state spot tier (post-bootstrap)."""
    return steady_tier_for_spot_universe(
        market_cap_rank,
        source_kind,
        collectible_limit=collectible_limit,
        auto_archive_excess=auto_archive_excess,
    )


def _spot_tier_target(
    row,
    config: dict[str, Any],
    *,
    in_bootstrap: bool,
) -> tuple[int, bool]:
    """Return (tier, locked) for a spot-only token row."""
    # Recent Alpha→Spot graduates: never archive for Top200 rank; keep current tier.
    graduated = 0
    try:
        graduated = int(row["graduated_spot"] or 0)
    except (KeyError, IndexError, TypeError):
        graduated = 0
    if graduated == 1:
        try:
            from collector.alpha_spot_graduation import (
                DEFAULT_GRADUATED_TIER,
                is_recent_alpha_graduate,
            )

            if is_recent_alpha_graduate(row):
                # Keep manual tier-0; otherwise hold current collectible tier (never demote
                # recent graduates to spot "excess" tier 3).
                current = int(row["tier"] or DEFAULT_GRADUATED_TIER)
                if current == 0:
                    return 0, int(row["tier_locked"] or 0) == 1
                if current >= ARCHIVED_TIER or current < 0:
                    current = DEFAULT_GRADUATED_TIER
                locked = int(row["tier_locked"] or 0) == 1
                return current, locked
        except Exception:
            current = int(row["tier"] or 1)
            if current < ARCHIVED_TIER:
                return current, int(row["tier_locked"] or 0) == 1

    rank_int = int(row["market_cap_rank"]) if row["market_cap_rank"] is not None else None
    top_locked = spot_top_tier_locked_count(config)
    collectible_limit = spot_collectible_limit(config)
    auto_archive = spot_auto_archive_excess(config)
    steady = steady_tier_for_spot_universe(
        rank_int,
        row["spot_source_kind"],
        top_locked=top_locked,
        collectible_limit=collectible_limit,
        auto_archive_excess=auto_archive,
    )
    if steady == ARCHIVED_TIER:
        return ARCHIVED_TIER, False
    # When archive is disabled, excess maps to tier 3 via steady_tier; if already in 2-9, keep.
    if (
        not auto_archive
        and not is_spot_collectible(
            rank_int,
            row["spot_source_kind"],
            collectible_limit=collectible_limit,
        )
    ):
        current = int(row["tier"] or 0)
        if AUTO_TIER_MIN <= current <= AUTO_TIER_MAX:
            return current, False
        return 3, False
    if in_bootstrap:
        return 1, False
    if rank_int is not None and rank_int <= top_locked:
        return 1, True
    if int(row["tier_locked"] or 0) == 1 and steady != 1:
        return steady, False
    return steady, False


def start_spot_tier_bootstrap(conn, db, config: dict[str, Any]) -> int:
    """Set collectible spot-only tokens to tier 1; archive the rest."""
    days = spot_tier_bootstrap_days(config)
    until = (now_datetime() + timedelta(days=days)).replace(microsecond=0)
    db.set_meta(conn, SPOT_TIER_BOOTSTRAP_UNTIL_META, until.isoformat())

    updated = 0
    rows = conn.execute(
        """
        SELECT id, tier, tier_locked, market_cap_rank, spot_source_kind,
               COALESCE(graduated_spot, 0) AS graduated_spot,
               alpha_listed_at, spot_listed_at
        FROM tokens
        WHERE is_spot_only = 1 AND is_manual = 0 AND tier != 0
        """
    ).fetchall()
    for row in rows:
        if int(row["tier"] or 0) == 0:
            continue
        new_tier, locked = _spot_tier_target(row, config, in_bootstrap=True)
        if int(row["tier"] or 0) != new_tier or int(row["tier_locked"] or 0) != (1 if locked else 0):
            db.set_token_tier(conn, int(row["id"]), new_tier, locked=locked)
            updated += 1
    return updated


def refresh_spot_only_tiers(conn, db, config: dict[str, Any]) -> int:
    """Apply spot-only tier policy: bootstrap week → collectible tier1; excess → archive."""
    until = spot_tier_bootstrap_until(conn, db)
    if until is None:
        count = start_spot_tier_bootstrap(conn, db, config)
        print(
            f"Spot tier bootstrap started: {count} tokens → tier 1 until "
            f"{until.isoformat() if (until := spot_tier_bootstrap_until(conn, db)) else '—'}"
        )
        return count

    now = now_datetime()
    in_bootstrap = now < until
    updated = 0
    rows = conn.execute(
        """
        SELECT id, tier, tier_locked, market_cap_rank, spot_source_kind,
               COALESCE(graduated_spot, 0) AS graduated_spot,
               alpha_listed_at, spot_listed_at
        FROM tokens
        WHERE is_spot_only = 1 AND is_manual = 0 AND tier != 0
        """
    ).fetchall()

    for row in rows:
        if int(row["tier"] or 0) == 0:
            continue
        token_id = int(row["id"])
        new_tier, locked = _spot_tier_target(row, config, in_bootstrap=in_bootstrap)
        current_tier = int(row["tier"] or 0)
        current_locked = int(row["tier_locked"] or 0)
        if current_tier != new_tier or current_locked != (1 if locked else 0):
            db.set_token_tier(conn, token_id, new_tier, locked=locked)
            updated += 1
    return updated


def priority_score(row, top10_min: float) -> float:
    """Higher score → higher tier (within auto-assignment quotas)."""
    score = 0.0
    top10 = float(row["top10_pct"] or 0)
    harvest = float(row["harvest_score"] or 0)
    phase = row["phase"] or "unknown"

    if row["in_watchlist"]:
        score += 1000
    if phase == "harvest":
        score += 500
        if top10 >= top10_min:
            score += 200
    elif phase == "accumulation":
        score += 300
        if top10 >= top10_min:
            score += 100
    elif phase == "distribution":
        score += 50

    if row["has_futures"]:
        score += 150

    score += harvest * 2
    score += top10 * 3
    return score


def is_in_bootstrap(conn, db, config: dict[str, Any]) -> bool:
    bootstrap_days = config.get("collector", {}).get("bootstrap_days", 7)
    started = db.ensure_bootstrap_started(conn)
    started_dt = parse_ts(started)
    if not started_dt:
        return True
    return now_datetime() < started_dt + timedelta(days=bootstrap_days)


def token_age_days(token_row, now: datetime | None = None) -> int | None:
    listing_time = token_row["listing_time"]
    if not listing_time:
        return None
    now = now or now_datetime()
    listed = datetime.fromtimestamp(listing_time / 1000, tz=APP_TZ)
    return (now - listed).days


OFFLINE_PROBE_INTERVAL_HOURS = 24.0


def _row_flag(token_row, key: str, default: int = 0) -> int:
    try:
        val = token_row[key]
    except (KeyError, IndexError, TypeError):
        return default
    if val is None:
        return default
    return int(val)


def is_due_for_collection(token_row, config: dict[str, Any], now: datetime | None = None) -> bool:
    now = now or now_datetime()
    tier = token_row["tier"] if token_row["tier"] is not None else 1
    if tier >= ARCHIVED_TIER:
        return False

    offline = _row_flag(token_row, "offline") == 1
    is_manual = _row_flag(token_row, "is_manual") == 1
    graduated = _row_flag(token_row, "graduated_spot") == 1
    # Offline Alpha (not manual / not graduated spot): tiers 0–1 keep native
    # cadence; tiers 2–9 probe once per day so dead coins do not thrash APIs.
    use_offline_probe = (
        offline
        and not is_manual
        and not graduated
        and tier >= 2
        and tier < ARCHIVED_TIER
    )

    if tier == 0:
        minutes = token_collect_interval_minutes(token_row, config)
        if not minutes or minutes <= 0:
            return False
        last = parse_ts(token_row["last_collected_at"])
        if last is None:
            return True
        return now >= last + timedelta(minutes=minutes)

    if use_offline_probe:
        last = parse_ts(token_row["last_collected_at"])
        if last is None:
            return True
        return now >= last + timedelta(hours=OFFLINE_PROBE_INTERVAL_HOURS)

    interval = tier_interval_hours(config, tier)
    if interval is None:
        return False

    last = parse_ts(token_row["last_collected_at"])
    if last is None:
        return True
    # A few seconds of runner jitter must not turn a half-hour tier into hourly.
    grace = 2 if tier == 1 and (config.get("runtime") or {}).get("serverless") else 0
    return now + timedelta(minutes=grace) >= last + timedelta(hours=interval)


def select_tokens_for_collection(
    conn,
    db,
    config: dict[str, Any],
    bootstrap: bool,
) -> tuple[list, dict[str, int]]:
    tokens = db.get_collectible_tokens(conn)
    due: list = []
    stats = {"total": len(tokens), "due": 0, "skipped": 0, "bootstrap": int(bootstrap)}

    if bootstrap:
        due = list(tokens)
    else:
        for token in tokens:
            if is_due_for_collection(token, config):
                due.append(token)
            else:
                stats["skipped"] += 1

    serverless = bool((config.get("runtime") or {}).get("serverless"))

    def _due_sort_key(row) -> tuple:
        last = parse_ts(row["last_collected_at"])
        spot = _row_flag(row, "is_spot_only")
        # GitHub US runners often get HTTP 451 on api.binance.com klines — Alpha web3 first.
        head: tuple = (spot,) if serverless else ()
        if last is None:
            return head + (0, 0.0, int(row["tier"] or 1), (row["symbol"] or ""))
        return head + (1, last.timestamp(), int(row["tier"] or 1), (row["symbol"] or ""))

    due.sort(key=_due_sort_key)
    stats["due"] = len(due)
    return due, stats


def _fetch_auto_assign_candidates(conn):
    return conn.execute(
        """
        SELECT t.*,
               s.top10_pct,
               s.has_futures,
               hs.harvest_score,
               hs.phase,
               CASE WHEN w.token_id IS NOT NULL THEN 1 ELSE 0 END AS in_watchlist
        FROM tokens t
        LEFT JOIN (
            SELECT s1.* FROM snapshots s1
            JOIN (
                SELECT token_id, MAX(captured_at) AS max_captured_at
                FROM snapshots GROUP BY token_id
            ) x ON x.token_id = s1.token_id AND x.max_captured_at = s1.captured_at
        ) s ON s.token_id = t.id
        LEFT JOIN (
            SELECT hs1.* FROM harvest_scores hs1
            JOIN (
                SELECT token_id, MAX(scored_at) AS max_scored_at
                FROM harvest_scores GROUP BY token_id
            ) y ON y.token_id = hs1.token_id AND y.max_scored_at = hs1.scored_at
        ) hs ON hs.token_id = t.id
        LEFT JOIN watchlist w ON w.token_id = t.id
        WHERE t.offline = 0 AND t.is_stock = 0 AND t.tier_locked = 0
          AND t.tier NOT IN (0, 10)
          AND COALESCE(t.is_spot_only, 0) = 0
          AND COALESCE(t.graduated_spot, 0) = 0
        """
    ).fetchall()


def _fetch_redistribute_2_to_9_candidates(conn):
    """Alpha + spot tokens currently in tiers 2-9 (includes locked)."""
    return conn.execute(
        """
        SELECT t.*,
               s.top10_pct,
               s.has_futures,
               hs.harvest_score,
               hs.phase,
               CASE WHEN w.token_id IS NOT NULL THEN 1 ELSE 0 END AS in_watchlist
        FROM tokens t
        LEFT JOIN (
            SELECT s1.* FROM snapshots s1
            JOIN (
                SELECT token_id, MAX(captured_at) AS max_captured_at
                FROM snapshots GROUP BY token_id
            ) x ON x.token_id = s1.token_id AND x.max_captured_at = s1.captured_at
        ) s ON s.token_id = t.id
        LEFT JOIN (
            SELECT hs1.* FROM harvest_scores hs1
            JOIN (
                SELECT token_id, MAX(scored_at) AS max_scored_at
                FROM harvest_scores GROUP BY token_id
            ) y ON y.token_id = hs1.token_id AND y.max_scored_at = hs1.scored_at
        ) hs ON hs.token_id = t.id
        LEFT JOIN watchlist w ON w.token_id = t.id
        WHERE t.offline = 0 AND t.is_stock = 0
          AND t.tier BETWEEN ? AND ?
        """,
        (AUTO_TIER_MIN, AUTO_TIER_MAX),
    ).fetchall()


def _distribute_evenly_across_tiers(rows: list, tier_by_id: dict[int, int]) -> None:
    """Assign remaining rows evenly into tiers AUTO_TIER_MIN..AUTO_TIER_MAX."""
    n = len(rows)
    if n == 0:
        return
    bucket_count = AUTO_TIER_MAX - AUTO_TIER_MIN + 1
    per_tier = n // bucket_count
    extra = n % bucket_count
    idx = 0
    for offset, tier in enumerate(range(AUTO_TIER_MIN, AUTO_TIER_MAX + 1)):
        count = per_tier + (1 if offset < extra else 0)
        for row in rows[idx : idx + count]:
            tier_by_id[int(row["id"])] = tier
        idx += count


def auto_assign_tiers(conn, db, config: dict[str, Any]) -> int:
    """One-time redistribution after migration freeze: tier 1 = existing + top N; rest even 2-9."""
    if is_in_bootstrap(conn, db, config):
        return 0

    if db.get_meta(conn, TIER_AUTO_REDISTRIBUTION_DONE_META):
        return 0

    redistribution_at_raw = db.get_meta(conn, TIER_REDISTRIBUTION_AT_META)
    redistribution_at = parse_ts(redistribution_at_raw) if redistribution_at_raw else None
    now = now_datetime()
    if redistribution_at is None or now < redistribution_at:
        return 0

    top10_min = config.get("strategy", {}).get("top10_min_pct", 95.0)
    promote_n = tier1_promote_from_pool(config)
    rows = list(_fetch_auto_assign_candidates(conn))
    if not rows:
        db.set_meta(conn, TIER_AUTO_REDISTRIBUTION_DONE_META, now_iso())
        return 0

    ranked = sorted(
        rows,
        key=lambda r: (-priority_score(r, top10_min), (r["symbol"] or "").upper()),
    )

    tier1_ids: set[int] = {int(r["id"]) for r in rows if int(r["tier"] or 0) == 1}
    pool = [r for r in ranked if int(r["id"]) not in tier1_ids and int(r["tier"] or 0) >= AUTO_TIER_MIN]
    for row in pool[:promote_n]:
        tier1_ids.add(int(row["id"]))

    remaining = [r for r in ranked if int(r["id"]) not in tier1_ids]
    tier_by_id: dict[int, int] = {tid: 1 for tid in tier1_ids}
    _distribute_evenly_across_tiers(remaining, tier_by_id)

    updated = 0
    for row in rows:
        new_tier = tier_by_id.get(int(row["id"]))
        if new_tier is None:
            continue
        if int(row["tier"] or 0) != new_tier:
            db.set_token_tier(conn, int(row["id"]), new_tier, locked=False)
            updated += 1

    db.set_meta(conn, TIER_AUTO_REDISTRIBUTION_DONE_META, now_iso())
    db.set_meta(conn, "last_tier_assignment_at", now_iso())
    return updated


def redistribute_tiers_2_to_9(conn, db, config: dict[str, Any]) -> dict[str, Any]:
    """Force-rank tokens in tiers 2-9 by priority_score and evenly assign into 2-9.

    Does not touch tiers 0/1/10. Includes Alpha and spot; clears tier_locked on write.
    """
    top10_min = float(config.get("strategy", {}).get("top10_min_pct", 95.0))
    rows = list(_fetch_redistribute_2_to_9_candidates(conn))
    if not rows:
        return {
            "updated": 0,
            "total": 0,
            "per_tier": {t: 0 for t in range(AUTO_TIER_MIN, AUTO_TIER_MAX + 1)},
            "top10_min_pct": top10_min,
        }

    ranked = sorted(
        rows,
        key=lambda r: (-priority_score(r, top10_min), (r["symbol"] or "").upper()),
    )
    tier_by_id: dict[int, int] = {}
    _distribute_evenly_across_tiers(ranked, tier_by_id)

    updated = 0
    for row in rows:
        token_id = int(row["id"])
        new_tier = tier_by_id.get(token_id)
        if new_tier is None:
            continue
        if int(row["tier"] or 0) != new_tier or int(row["tier_locked"] or 0) != 0:
            db.set_token_tier(conn, token_id, new_tier, locked=False)
            updated += 1

    per_tier: dict[int, int] = {t: 0 for t in range(AUTO_TIER_MIN, AUTO_TIER_MAX + 1)}
    for tier in tier_by_id.values():
        per_tier[int(tier)] = per_tier.get(int(tier), 0) + 1

    db.set_meta(conn, "last_tier_assignment_at", now_iso())
    return {
        "updated": updated,
        "total": len(rows),
        "per_tier": per_tier,
        "top10_min_pct": top10_min,
        "scores": [
            {
                "symbol": r["symbol"],
                "score": priority_score(r, top10_min),
                "tier": tier_by_id[int(r["id"])],
            }
            for r in ranked
        ],
    }


def graduate_new_alpha_tiers(conn, db, config: dict[str, Any]) -> dict[str, Any]:
    """After N-day tier-1 observation, unlock new Alpha tokens and rank into tiers 2-9."""
    days = alpha_new_token_tier1_days(config)
    cutoff = now_datetime() - timedelta(days=days)
    rows = conn.execute(
        """
        SELECT t.*
        FROM tokens t
        WHERE t.source_type = 'alpha'
          AND t.offline = 0
          AND COALESCE(t.is_stock, 0) = 0
          AND COALESCE(t.is_manual, 0) = 0
          AND COALESCE(t.is_spot_only, 0) = 0
          AND COALESCE(t.graduated_spot, 0) = 0
          AND t.tier = 1
          AND COALESCE(t.tier_locked, 0) = 1
        """
    ).fetchall()

    graduated: list[int] = []
    for row in rows:
        anchor_raw = row["alpha_listed_at"] or row["created_at"]
        anchor = parse_ts(anchor_raw) if anchor_raw else None
        if anchor is None or anchor > cutoff:
            continue
        token_id = int(row["id"])
        db.set_token_tier(conn, token_id, AUTO_TIER_MIN, locked=False)
        graduated.append(token_id)

    if not graduated:
        return {"graduated": 0, "redistributed": 0, "token_ids": []}

    result = redistribute_tiers_2_to_9(conn, db, config)
    return {
        "graduated": len(graduated),
        "redistributed": result.get("updated", 0),
        "token_ids": graduated,
        "per_tier": result.get("per_tier"),
    }


def estimate_daily_api_calls(due_tokens: list, config: dict[str, Any]) -> dict[str, int]:
    per_day = 0
    for token in due_tokens:
        tier = token["tier"] if token["tier"] is not None else 1
        if tier == 0:
            minutes = token_collect_interval_minutes(token, config) or DEFAULT_TIER0_INTERVAL_MINUTES
            if minutes > 0:
                per_day += int(24 * 60 / minutes)
            continue
        hours = tier_interval_hours(config, tier) or 24
        if hours <= 0:
            continue
        per_day += int(24 / hours)
    dynamic_calls = per_day
    return {
        "estimated_dynamic_calls_per_day": dynamic_calls,
        "estimated_total_calls_per_day": dynamic_calls + 24 + 1,
        "note": "含 token list 同步与 futures 检测的粗算",
    }

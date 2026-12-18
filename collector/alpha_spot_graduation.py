#!/usr/bin/env python3
"""Alpha → Spot same-row graduation and review-queue helpers."""

from __future__ import annotations

import json
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.tier_manager import (
    ARCHIVED_TIER,
    spot_auto_archive_excess,
    spot_collectible_limit,
    spot_top_tier_locked_count,
    steady_tier_for_spot_universe,
)
from db.timezone import now_datetime, now_iso, parse_ts

GRADUATION_WINDOW_HOURS = 24
# Recent Alpha→Spot graduates stay collectible even outside Top200.
GRADUATED_KEEP_DAYS = 365
DEFAULT_GRADUATED_TIER = 1

REVIEW_POSSIBLE_GRADUATED = "review_possible_graduated_spot"
REVIEW_POSSIBLE_DELIST = "review_possible_delist"
REVIEW_DUPLICATE_SYMBOL = "review_duplicate_symbol"
REVIEW_ZOMBIE_AMBIGUOUS = "review_zombie_ambiguous"

REVIEW_REASON_TYPES = frozenset(
    {
        REVIEW_POSSIBLE_GRADUATED,
        REVIEW_POSSIBLE_DELIST,
        REVIEW_DUPLICATE_SYMBOL,
        REVIEW_ZOMBIE_AMBIGUOUS,
    }
)


def _preferred_pairs_for_symbol(symbol: str, trading_pairs: set[str]) -> list[str]:
    sym = (symbol or "").upper()
    if not sym:
        return []
    preferred: list[str] = []
    for quote in ("USDT", "USDC", "FDUSD", "BTC", "ETH", "BNB", "TRY"):
        pair = f"{sym}{quote}"
        if pair in trading_pairs and pair not in preferred:
            preferred.append(pair)
    return preferred


def resolve_spot_pair_for_token(token_row, trading_pairs: set[str]) -> str | None:
    stored = (token_row["spot_pair"] or "").upper().strip()
    if stored and stored in trading_pairs:
        return stored
    pairs = _preferred_pairs_for_symbol(token_row["symbol"] or "", trading_pairs)
    return pairs[0] if pairs else None


def _hours_between(a: str | None, b: str | None) -> float | None:
    da = parse_ts(a) if a else None
    db = parse_ts(b) if b else None
    if not da or not db:
        return None
    return abs((da - db).total_seconds()) / 3600.0


def graduation_keep_anchor_iso(token_row) -> str | None:
    """Timestamp for how long ago this row left Alpha for spot (graduation recency).

    Use spot_listed_at (actual graduation), not alpha_listed_at — old Alpha listings
    must not skip keep-collectible / tier rules right after graduating to spot.
    """
    return token_row["spot_listed_at"] or None


def is_recent_alpha_graduate(
    token_row,
    *,
    keep_days: int = GRADUATED_KEEP_DAYS,
    now=None,
) -> bool:
    """True if this Alpha→Spot graduate is still inside the keep-collectible window."""
    raw = graduation_keep_anchor_iso(token_row)
    dt = parse_ts(raw) if raw else None
    if not dt:
        # Live graduation without dates: treat as recent.
        return True
    ref = now or now_datetime()
    return dt >= (ref - timedelta(days=int(keep_days)))


def resolve_graduated_collectible_tier(
    token_row,
    *,
    config: dict[str, Any] | None = None,
    market_cap_rank: int | None = None,
    source_kind: str | None = None,
    force_collectible: bool | None = None,
) -> int:
    """Tier for same-row graduation: keep Alpha tier; never archive recent grads for rank."""
    config = config or {}
    prev = int(token_row["tier"] if token_row["tier"] is not None else DEFAULT_GRADUATED_TIER)
    if prev < 0 or prev >= ARCHIVED_TIER:
        prev = DEFAULT_GRADUATED_TIER

    rank = market_cap_rank
    if rank is None and token_row["market_cap_rank"] is not None:
        rank = int(token_row["market_cap_rank"])
    kind = source_kind or token_row["spot_source_kind"] or "graduated_spot"
    collectible_limit = spot_collectible_limit(config)
    top_locked = spot_top_tier_locked_count(config)
    auto_archive = spot_auto_archive_excess(config)

    if force_collectible is False:
        return ARCHIVED_TIER

    # Recent graduates (default for live path): keep original Alpha tier.
    if force_collectible is True or is_recent_alpha_graduate(token_row):
        in_pool = (rank is not None and int(rank) <= collectible_limit) or (
            kind == "market_cap_top200"
        )
        if in_pool:
            steady = steady_tier_for_spot_universe(
                rank,
                kind if kind == "market_cap_top200" else kind,
                top_locked=top_locked,
                collectible_limit=collectible_limit,
                auto_archive_excess=False,
            )
            if steady < ARCHIVED_TIER:
                # Prefer tighter (higher-frequency) of original vs pool mapping.
                return min(prev, steady) if prev > 0 else steady
        return prev

    # Older than keep window: fall back to normal spot pool rules (may archive).
    in_pool = (rank is not None and int(rank) <= collectible_limit) or (
        kind == "market_cap_top200"
    )
    if not in_pool:
        return ARCHIVED_TIER
    steady = steady_tier_for_spot_universe(
        rank,
        kind,
        top_locked=top_locked,
        collectible_limit=collectible_limit,
        auto_archive_excess=auto_archive,
    )
    if steady >= ARCHIVED_TIER:
        return ARCHIVED_TIER
    return steady


def evaluate_graduation(
    conn,
    token_row,
    *,
    trading_pairs: set[str],
    spot_onboard_by_pair: dict[str, str] | None = None,
    offline_at: str | None = None,
    window_hours: float = GRADUATION_WINDOW_HOURS,
) -> dict[str, Any]:
    """Score whether an offline Alpha token should graduate to spot on the same row."""
    result: dict[str, Any] = {
        "confidence": "none",
        "spot_pair": None,
        "spot_listed_at": None,
        "reasons": [],
        "action": "none",
        "hours_gap": None,
    }

    spot_pair = resolve_spot_pair_for_token(token_row, trading_pairs)
    if not spot_pair:
        result["confidence"] = "low"
        result["reasons"].append("no_spot_pair_on_exchange")
        result["action"] = "review"
        return result

    result["spot_pair"] = spot_pair
    result["reasons"].append("spot_pair_listed")

    onboard = None
    if spot_onboard_by_pair:
        onboard = spot_onboard_by_pair.get(spot_pair)
    if not onboard and token_row["spot_listed_at"]:
        onboard = token_row["spot_listed_at"]
    result["spot_listed_at"] = onboard

    offline_ts = offline_at or now_iso()
    ev = conn.execute(
        """
        SELECT event_time FROM events
        WHERE token_id = ? AND event_type IN (
            'alpha_offline_detected', 'alpha_delisted', 'alpha_graduated_spot'
        )
        ORDER BY event_time DESC LIMIT 1
        """,
        (int(token_row["id"]),),
    ).fetchone()
    if ev and ev["event_time"]:
        offline_ts = ev["event_time"]

    gap = _hours_between(onboard, offline_ts)
    result["hours_gap"] = gap

    has_spot_event = conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ? AND event_type = 'spot_listed' LIMIT 1
        """,
        (int(token_row["id"]),),
    ).fetchone()
    has_listing_cex = conn.execute(
        """
        SELECT 1 FROM snapshots
        WHERE token_id = ? AND listing_cex = 1 LIMIT 1
        """,
        (int(token_row["id"]),),
    ).fetchone()

    if gap is not None and gap <= window_hours:
        result["confidence"] = "high"
        result["reasons"].append(f"time_window_{gap:.1f}h")
        result["action"] = "graduate"
        return result

    if has_spot_event or has_listing_cex:
        result["confidence"] = "medium"
        result["reasons"].append("prior_spot_evidence")
        result["action"] = "review"
        return result

    if gap is not None:
        result["confidence"] = "medium"
        result["reasons"].append(f"time_gap_too_large_{gap:.1f}h")
        result["action"] = "review"
        return result

    result["confidence"] = "medium"
    result["reasons"].append("spot_pair_without_timing")
    result["action"] = "review"
    return result


def upsert_review_reason(
    conn,
    *,
    token_id: int,
    reason_type: str,
    reason_label: str,
    confidence: str,
    details: dict[str, Any] | None = None,
    evidence_source: str = "graduation_evaluator",
    related_token_id: int | None = None,
) -> None:
    existing = conn.execute(
        "SELECT resolved_by FROM token_lifecycle_reasons WHERE token_id = ?",
        (token_id,),
    ).fetchone()
    if existing and existing["resolved_by"] == "manual":
        return
    conn.execute(
        """
        INSERT INTO token_lifecycle_reasons (
            token_id, reason_type, reason_label, confidence,
            evidence_source, evidence_url, evidence_title,
            related_token_id, details_json, resolved_at, resolved_by
        ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, 'pending')
        ON CONFLICT(token_id) DO UPDATE SET
            reason_type = excluded.reason_type,
            reason_label = excluded.reason_label,
            confidence = excluded.confidence,
            evidence_source = excluded.evidence_source,
            related_token_id = excluded.related_token_id,
            details_json = excluded.details_json,
            resolved_at = excluded.resolved_at,
            resolved_by = CASE
                WHEN token_lifecycle_reasons.resolved_by = 'manual' THEN 'manual'
                ELSE 'pending'
            END
        """,
        (
            token_id,
            reason_type,
            reason_label,
            confidence,
            evidence_source,
            related_token_id,
            json.dumps(details or {}, ensure_ascii=False),
            now_iso(),
        ),
    )


def find_conflicting_live_token(
    conn,
    token_id: int,
    *,
    spot_pair: str | None = None,
    symbol: str | None = None,
) -> dict[str, Any] | None:
    """Return another row that already owns this spot pair / active same symbol."""
    pair = (spot_pair or "").upper().strip()
    sym = (symbol or "").upper().strip()
    if pair:
        row = conn.execute(
            """
            SELECT id, symbol, spot_pair, offline, graduated_spot, tier,
                   (SELECT COUNT(*) FROM snapshots s WHERE s.token_id = t.id) AS snap_count
            FROM tokens t
            WHERE t.id != ?
              AND UPPER(COALESCE(t.spot_pair, '')) = ?
              AND (
                    COALESCE(t.offline, 0) = 0
                 OR COALESCE(t.graduated_spot, 0) = 1
                 OR COALESCE(t.is_manual, 0) = 1
                 OR EXISTS (SELECT 1 FROM snapshots s WHERE s.token_id = t.id)
              )
            ORDER BY
              CASE WHEN EXISTS (SELECT 1 FROM snapshots s WHERE s.token_id = t.id) THEN 0 ELSE 1 END,
              COALESCE(t.graduated_spot, 0) DESC,
              t.id DESC
            LIMIT 1
            """,
            (token_id, pair),
        ).fetchone()
        if row:
            return dict(row)
    if sym:
        row = conn.execute(
            """
            SELECT id, symbol, spot_pair, offline, graduated_spot, tier,
                   (SELECT COUNT(*) FROM snapshots s WHERE s.token_id = t.id) AS snap_count
            FROM tokens t
            WHERE t.id != ?
              AND UPPER(t.symbol) = ?
              AND EXISTS (SELECT 1 FROM snapshots s WHERE s.token_id = t.id)
            ORDER BY (SELECT COUNT(*) FROM snapshots s WHERE s.token_id = t.id) DESC
            LIMIT 1
            """,
            (token_id, sym),
        ).fetchone()
        if row:
            return dict(row)
    return None


def enqueue_review(
    db,
    conn,
    token_row,
    evaluation: dict[str, Any],
    *,
    reason_type: str = REVIEW_POSSIBLE_GRADUATED,
    related_token_id: int | None = None,
    reason_label: str | None = None,
) -> None:
    symbol = token_row["symbol"] or "?"
    label = reason_label or (
        f"{symbol} 待确认：疑似 Alpha→现货（{evaluation.get('confidence')}）"
    )
    upsert_review_reason(
        conn,
        token_id=int(token_row["id"]),
        reason_type=reason_type,
        reason_label=label,
        confidence=str(evaluation.get("confidence") or "medium"),
        related_token_id=related_token_id,
        details={
            "spot_pair": evaluation.get("spot_pair"),
            "spot_listed_at": evaluation.get("spot_listed_at"),
            "hours_gap": evaluation.get("hours_gap"),
            "reasons": evaluation.get("reasons"),
            "related_token_id": related_token_id,
            "suggested": (
                "pick_keep_row"
                if reason_type == REVIEW_DUPLICATE_SYMBOL
                else "confirm_graduated_spot_or_archive"
            ),
        },
    )
    recent = conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ? AND event_type = 'alpha_review_needed'
          AND event_time >= ?
        LIMIT 1
        """,
        (int(token_row["id"]), (now_datetime() - timedelta(hours=20)).isoformat()),
    ).fetchone()
    if not recent:
        db.insert_event(
            conn,
            {
                "token_id": int(token_row["id"]),
                "event_type": "alpha_review_needed",
                "event_time": now_iso(),
                "title": label,
                "source": "auto",
                "metadata": evaluation,
            },
        )


def graduate_token(
    db,
    conn,
    token_id: int,
    *,
    spot_pair: str,
    spot_listed_at: str | None = None,
    config: dict[str, Any] | None = None,
    market_cap_rank: int | None = None,
    source_kind: str | None = None,
    resolved_by: str = "auto",
    force_collectible: bool | None = None,
) -> dict[str, Any]:
    """Same-row Alpha→Spot graduation (Plan A)."""
    config = config or {}
    token = conn.execute("SELECT * FROM tokens WHERE id = ?", (token_id,)).fetchone()
    if not token:
        return {"ok": False, "error": "missing_token"}

    listed_at = spot_listed_at or token["spot_listed_at"] or now_iso()
    rank = market_cap_rank
    if rank is None and token["market_cap_rank"] is not None:
        rank = int(token["market_cap_rank"])
    kind = source_kind or token["spot_source_kind"] or "graduated_spot"
    token_for_tier = dict(token)
    token_for_tier["spot_listed_at"] = listed_at
    if force_collectible is None:
        force_collectible = True
    new_tier = resolve_graduated_collectible_tier(
        token_for_tier,
        config=config,
        market_cap_rank=rank,
        source_kind=kind,
        force_collectible=force_collectible,
    )
    conn.execute(
        """
        UPDATE tokens SET
            graduated_spot = 1,
            offline = 0,
            spot_pair = ?,
            spot_listed_at = COALESCE(?, spot_listed_at),
            spot_source_kind = COALESCE(?, spot_source_kind),
            market_cap_rank = COALESCE(?, market_cap_rank),
            -- Keep Alpha-style collection/UI (top10 etc.), like manual OPG/KAT.
            -- Preserve is_spot_only=1 when already forced to spot-price mode.
            is_spot_only = CASE WHEN COALESCE(is_spot_only, 0) = 1 THEN 1 ELSE 0 END,
            tier = ?,
            tier_locked = 0,
            updated_at = ?
        WHERE id = ?
        """,
        (
            spot_pair.upper(),
            listed_at,
            kind,
            rank,
            int(new_tier),
            now_iso(),
            token_id,
        ),
    )

    conn.execute(
        """
        INSERT INTO token_lifecycle_reasons (
            token_id, reason_type, reason_label, confidence,
            evidence_source, details_json, resolved_at, resolved_by
        ) VALUES (?, 'graduated_spot', ?, 'high', 'graduation_pipeline', ?, ?, ?)
        ON CONFLICT(token_id) DO UPDATE SET
            reason_type = 'graduated_spot',
            reason_label = excluded.reason_label,
            confidence = 'high',
            evidence_source = excluded.evidence_source,
            details_json = excluded.details_json,
            resolved_at = excluded.resolved_at,
            resolved_by = excluded.resolved_by
        """,
        (
            token_id,
            f"{token['symbol']}: 已毕业现货（同条过渡）",
            json.dumps(
                {"spot_pair": spot_pair.upper(), "tier": new_tier},
                ensure_ascii=False,
            ),
            now_iso(),
            resolved_by,
        ),
    )

    if not conn.execute(
        """
        SELECT 1 FROM events
        WHERE token_id = ? AND event_type = 'alpha_graduated_spot'
        LIMIT 1
        """,
        (token_id,),
    ).fetchone():
        db.insert_event(
            conn,
            {
                "token_id": token_id,
                "event_type": "alpha_graduated_spot",
                "event_time": listed_at,
                "title": f"{token['symbol']}: Alpha 毕业上现货（{spot_pair.upper()}）",
                "source": "auto" if resolved_by == "auto" else "manual",
                "metadata": {"spot_pair": spot_pair.upper(), "tier": new_tier},
            },
        )

    return {
        "ok": True,
        "token_id": token_id,
        "tier": new_tier,
        "spot_pair": spot_pair.upper(),
    }


def archive_zombie_token(
    db,
    conn,
    token_id: int,
    *,
    resolved_by: str = "auto",
    reason_label: str | None = None,
) -> None:
    token = conn.execute("SELECT symbol FROM tokens WHERE id = ?", (token_id,)).fetchone()
    symbol = token["symbol"] if token else str(token_id)
    conn.execute(
        """
        UPDATE tokens SET
            offline = 1,
            tier = ?,
            tier_locked = 0,
            graduated_spot = 0,
            is_spot_only = 0,
            updated_at = ?
        WHERE id = ?
        """,
        (ARCHIVED_TIER, now_iso(), token_id),
    )
    conn.execute(
        """
        INSERT INTO token_lifecycle_reasons (
            token_id, reason_type, reason_label, confidence,
            evidence_source, details_json, resolved_at, resolved_by
        ) VALUES (?, 'alpha_removed_unverified', ?, 'high', 'zombie_cleanup', '{}', ?, ?)
        ON CONFLICT(token_id) DO UPDATE SET
            reason_type = excluded.reason_type,
            reason_label = excluded.reason_label,
            confidence = 'high',
            evidence_source = excluded.evidence_source,
            resolved_at = excluded.resolved_at,
            resolved_by = excluded.resolved_by
        """,
        (
            token_id,
            reason_label or f"{symbol}: 历史僵尸 Alpha（无采集记录）已归档",
            now_iso(),
            resolved_by,
        ),
    )


def build_spot_onboard_iso_map(client) -> dict[str, str]:
    """Map trading pair → ISO onboard time for graduation timing."""
    from db.models import onboard_ms_to_iso

    out: dict[str, str] = {}
    try:
        payload = client._request_futures_json(
            "GET",
            "https://api.binance.com/api/v3/exchangeInfo",
        )
        for item in payload.get("symbols") or []:
            if item.get("status") != "TRADING":
                continue
            sym = str(item.get("symbol") or "").upper()
            raw = item.get("onboardDate")
            if not sym or raw in (None, ""):
                continue
            iso = onboard_ms_to_iso(int(raw))
            if iso:
                out[sym] = iso
    except Exception:
        client.load_spot_onboard_dates()
        for pair, ms in (client._spot_onboard_ms or {}).items():
            if ms:
                iso = onboard_ms_to_iso(ms)
                if iso:
                    out[pair] = iso
    return out


def handle_token_offline_graduation(
    db,
    conn,
    client,
    token_row,
    config: dict[str, Any],
    *,
    trading_pairs: set[str] | None = None,
    spot_onboard_by_pair: dict[str, str] | None = None,
) -> str | None:
    """After Alpha offline: graduate, enqueue review, or leave alone."""
    graduated = 0
    try:
        graduated = int(token_row["graduated_spot"] or 0)
    except (IndexError, KeyError, TypeError):
        graduated = 0
    if graduated == 1:
        return None
    if int(token_row["is_manual"] or 0) == 1:
        return None

    pairs = trading_pairs if trading_pairs is not None else (client.load_spot_trading_pairs() or set())
    onboard = spot_onboard_by_pair if spot_onboard_by_pair is not None else build_spot_onboard_iso_map(client)

    evaluation = evaluate_graduation(
        conn,
        token_row,
        trading_pairs=pairs,
        spot_onboard_by_pair=onboard,
    )
    if evaluation["action"] == "graduate" and evaluation.get("spot_pair"):
        conflict = find_conflicting_live_token(
            conn,
            int(token_row["id"]),
            spot_pair=evaluation["spot_pair"],
            symbol=token_row["symbol"],
        )
        if conflict:
            evaluation = {
                **evaluation,
                "confidence": "medium",
                "action": "review",
                "reasons": list(evaluation.get("reasons") or []) + ["duplicate_live_row"],
            }
            enqueue_review(
                db,
                conn,
                token_row,
                evaluation,
                reason_type=REVIEW_DUPLICATE_SYMBOL,
                related_token_id=int(conflict["id"]),
                reason_label=(
                    f"{token_row['symbol'] or '?'}: 同名/同现货对已有活跃条目 "
                    f"#{conflict['id']}，请人工指定保留行"
                ),
            )
            return "review"
        graduate_token(
            db,
            conn,
            int(token_row["id"]),
            spot_pair=evaluation["spot_pair"],
            spot_listed_at=evaluation.get("spot_listed_at"),
            config=config,
            resolved_by="auto",
        )
        return "graduated"
    if evaluation["action"] == "review":
        # No spot pair: do not auto-label as possible delist. Pause / unverified
        # reasons are owned by token_lifecycle_reasoner (keeps 0–1 collecting).
        if not evaluation.get("spot_pair"):
            return None
        enqueue_review(
            db,
            conn,
            token_row,
            evaluation,
            reason_type=REVIEW_POSSIBLE_GRADUATED,
        )
        return "review"
    return None


def list_pending_reviews(conn, *, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT r.*, t.symbol, t.spot_pair, t.offline, t.tier,
               COALESCE(t.graduated_spot, 0) AS graduated_spot,
               t.alpha_listed_at, t.spot_listed_at
        FROM token_lifecycle_reasons r
        JOIN tokens t ON t.id = r.token_id
        WHERE r.resolved_by = 'pending'
          AND r.reason_type LIKE 'review_%'
        ORDER BY r.resolved_at DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def count_pending_reviews(conn) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) AS c FROM token_lifecycle_reasons
        WHERE resolved_by = 'pending' AND reason_type LIKE 'review_%'
        """
    ).fetchone()
    return int(row["c"] if row and "c" in row.keys() else row[0])


def restore_recent_graduated_collectibles(
    db,
    conn,
    *,
    default_tier: int = DEFAULT_GRADUATED_TIER,
    keep_days: int = GRADUATED_KEEP_DAYS,
) -> list[dict[str, Any]]:
    """One-shot: un-archive recent graduated Alpha→Spot rows to default_tier.

    Returns the list of tokens that were moved from archived (≥10) back to collectible.
    Already-collectible recent graduates are left unchanged.
    """
    restored: list[dict[str, Any]] = []
    rows = conn.execute(
        """
        SELECT id, symbol, tier, spot_pair, alpha_listed_at, spot_listed_at,
               COALESCE(graduated_spot, 0) AS graduated_spot, offline
        FROM tokens
        WHERE COALESCE(graduated_spot, 0) = 1
        ORDER BY UPPER(symbol), id
        """
    ).fetchall()
    for row in rows:
        if not is_recent_alpha_graduate(row, keep_days=keep_days):
            continue
        old_tier = int(row["tier"] if row["tier"] is not None else ARCHIVED_TIER)
        if old_tier < ARCHIVED_TIER:
            continue
        new_tier = int(default_tier)
        if new_tier < 0 or new_tier >= ARCHIVED_TIER:
            new_tier = DEFAULT_GRADUATED_TIER
        # Lock so spot-tier refresh / auto-assign cannot demote back to tier 3.
        db.set_token_tier(conn, int(row["id"]), new_tier, locked=True)
        conn.execute(
            """
            UPDATE tokens SET
                offline = 0,
                graduated_spot = 1,
                is_spot_only = CASE WHEN COALESCE(is_spot_only, 0) = 1 THEN 1 ELSE 0 END,
                updated_at = ?
            WHERE id = ?
            """,
            (now_iso(), int(row["id"])),
        )
        restored.append(
            {
                "token_id": int(row["id"]),
                "symbol": row["symbol"],
                "spot_pair": row["spot_pair"],
                "old_tier": old_tier,
                "new_tier": new_tier,
                "alpha_listed_at": row["alpha_listed_at"],
            }
        )
    return restored


if __name__ == "__main__":
    from db.models import get_db, load_config

    _db = get_db(load_config())
    with _db.connect() as _conn:
        _items = restore_recent_graduated_collectibles(_db, _conn)
    print(f"restored {len(_items)} recent graduated tokens → tier {DEFAULT_GRADUATED_TIER}")
    for _it in _items:
        print(
            f"  {_it['symbol']}: tier {_it['old_tier']} → {_it['new_tier']} "
            f"({_it['spot_pair']}) alpha={_it['alpha_listed_at']}"
        )

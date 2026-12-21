from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.alerts import record_collector_abort
from collector.client import BinanceClient, is_binance_geo_block
from collector.coinalyze import POSITION, FuturesFallback, observe
from collector.fetch_token_list import sync_token_list
from collector.listing_dates import update_token_listing_dates
from collector.log import get_logger
from collector.spot_universe import (
    SpotPairNotListed,
    resolve_collectible_spot_pair,
    spot_base_from_pair,
    sync_spot_universe,
)
from collector.token_lifecycle_reasoner import resolve_all_lifecycle_reasons
from collector.tier_manager import (
    auto_assign_tiers,
    estimate_daily_api_calls,
    graduate_new_alpha_tiers,
    is_in_bootstrap,
    refresh_spot_only_tiers,
    select_tokens_for_collection,
)
from db.backends import collection_cycle
from db.models import Database, get_db, is_serverless_mode, load_config, parse_float, parse_int
from db.timezone import now_iso
from events.detect_changes import run_event_detection
from scorer.harvest_score import score_all_tokens

logger = get_logger("fetch_snapshots")


def evaluate_cycle_abort(
    *,
    now_monotonic: float,
    deadline: float | None,
    consecutive_failures: int,
    abort_consecutive: int,
    count: int,
    errors: int,
    abort_min_attempts: int,
    abort_error_rate: float,
) -> str | None:
    """Return abort reason if cycle should stop early, else None."""
    if deadline is not None and now_monotonic >= deadline:
        return "cycle_timeout"
    if abort_consecutive > 0 and consecutive_failures >= abort_consecutive:
        return "consecutive_failures"
    attempts = count + errors
    if (
        abort_min_attempts > 0
        and attempts >= abort_min_attempts
        and attempts > 0
        and (errors / attempts) >= abort_error_rate
    ):
        return "error_rate"
    return None


def pick_field(*sources: dict, keys: tuple[str, ...]) -> Any:
    for source in sources:
        if not source:
            continue
        for key in keys:
            if source.get(key) not in (None, ""):
                return source.get(key)
    return None


def futures_lookup_symbol(token_row, list_data: dict) -> str:
    """Use Alpha list symbol for futures when available (avoids wrong O1USDT lookups)."""
    for key in ("symbol", "name"):
        val = (list_data.get(key) or "").strip()
        if val:
            return val.upper()
    return (token_row["symbol"] or "").upper()


def list_data_for_token(list_by_alpha: dict, token_row, raw_list: list[dict]) -> dict:
    data = list_by_alpha.get(token_row["alpha_id"], {})
    if data:
        return data
    contract = (token_row["contract_address"] or "").strip().lower()
    chain_id = str(token_row["chain_id"])
    for item in raw_list:
        if str(item.get("chainId")) != chain_id:
            continue
        if (item.get("contractAddress") or "").strip().lower() == contract:
            return item
    return {}


def compute_circulation_rate(list_data: dict, dynamic_data: dict) -> float | None:
    circ = parse_float(
        pick_field(
            list_data,
            dynamic_data,
            keys=("allChainCirculatingSupply", "circulatingSupply"),
        )
    )
    denom = parse_float(
        pick_field(
            list_data,
            dynamic_data,
            keys=("allChainMaxSupply", "maxSupply", "totalSupply"),
        )
    )
    if circ is None or denom is None or denom <= 0:
        return None
    return round(circ / denom * 100, 4)


FUTURES_METRIC_FIELDS = (
    "funding_rate",
    "last_funding_rate",
    "funding_interval_hours",
    "next_funding_time",
    "futures_open_interest",
    "futures_ls_account_ratio",
    "futures_ls_position_ratio",
)


def apply_funding_fallback(
    snapshot: dict[str, Any],
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep last known futures metrics when API returns empty or unchanged data."""
    if not snapshot.get("has_futures"):
        return snapshot
    prev = previous or {}
    for field in FUTURES_METRIC_FIELDS:
        if snapshot.get(field) is None and prev.get(field) is not None:
            snapshot[field] = prev[field]
    if snapshot.get("funding_rate") is None and snapshot.get("last_funding_rate") is not None:
        snapshot["funding_rate"] = snapshot["last_funding_rate"]
    if snapshot.get("last_funding_rate") is None and snapshot.get("funding_rate") is not None:
        snapshot["last_funding_rate"] = snapshot["funding_rate"]
    if snapshot.get("funding_interval_hours") is None:
        snapshot["funding_interval_hours"] = prev.get("funding_interval_hours") or 8
    return snapshot


def build_snapshot(
    token_row,
    list_data: dict,
    dynamic_data: dict,
    has_futures: bool | None,
    captured_at: str,
    funding_data: dict[str, Any] | None = None,
    previous_funding: dict[str, Any] | None = None,
    *,
    allow_fallback: bool = True,
) -> dict:
    top10 = parse_float(dynamic_data.get("top10HoldersPercentage"))
    if top10 is None:
        top10 = parse_float(list_data.get("holdersTop10Percent"))

    listing_cex = parse_int(list_data.get("listingCex"))
    if token_row["source_type"] == "custom" and listing_cex is None:
        listing_cex = 1

    market_cap = parse_float(pick_field(list_data, dynamic_data, keys=("marketCap",)))
    fdv = parse_float(pick_field(list_data, dynamic_data, keys=("fdv",)))
    funding = funding_data or {}

    snapshot = {
        "token_id": token_row["id"],
        "captured_at": captured_at,
        "price": parse_float(pick_field(list_data, dynamic_data, keys=("price",))),
        "holders": parse_int(pick_field(list_data, dynamic_data, keys=("holders",))),
        "top10_pct": top10,
        "dev_pct": parse_float(dynamic_data.get("devHoldingPercent")),
        "smart_money_pct": parse_float(dynamic_data.get("smartMoneyHoldingPercent")),
        "kol_pct": parse_float(dynamic_data.get("kolHoldingPercent")),
        "pro_pct": parse_float(dynamic_data.get("proHoldingPercent")),
        "kol_holders": parse_int(dynamic_data.get("kolHolders")),
        "kyc_holder_count": parse_int(dynamic_data.get("kycHolderCount")),
        "liquidity": parse_float(pick_field(list_data, dynamic_data, keys=("liquidity",))),
        "volume_24h": parse_float(pick_field(list_data, dynamic_data, keys=("volume24h", "volume24h"))),
        "market_cap": market_cap,
        "fdv": fdv,
        "circulation_rate": compute_circulation_rate(list_data, dynamic_data),
        "percent_change_24h": parse_float(
            pick_field(list_data, dynamic_data, keys=("percentChange24h",))
        ),
        "mul_point": parse_int(list_data.get("mulPoint")),
        "listing_cex": listing_cex or 0,
        "online_tge": parse_int(list_data.get("onlineTge")) or 0,
        "online_airdrop": parse_int(list_data.get("onlineAirdrop")) or 0,
        "has_futures": int(has_futures) if has_futures is not None else None,
        "funding_rate": parse_float(funding.get("funding_rate")),
        "last_funding_rate": parse_float(funding.get("last_funding_rate")),
        "funding_interval_hours": parse_int(funding.get("funding_interval_hours")),
        "next_funding_time": funding.get("next_funding_time"),
        "futures_open_interest": parse_float(funding.get("futures_open_interest")),
        "futures_ls_account_ratio": parse_float(funding.get("futures_ls_account_ratio")),
        "futures_ls_position_ratio": parse_float(funding.get("futures_ls_position_ratio")),
    }
    return apply_funding_fallback(snapshot, previous_funding) if allow_fallback else snapshot


def enrich_graduated_with_spot_klines(
    db: Database,
    client: BinanceClient,
    token_row,
    snapshot: dict[str, Any],
    conn,
) -> dict[str, Any]:
    """Refresh spot klines for graduated rows so charts can fall back without is_spot_only."""
    catalog_ok = client.spot_exchange_catalog_available()
    trading_pairs = client.load_spot_trading_pairs() if catalog_ok else set()
    resolved = resolve_collectible_spot_pair(
        token_row, trading_pairs, catalog_available=catalog_ok
    )
    if not resolved or not catalog_ok:
        return snapshot
    try:
        klines = client.fetch_spot_klines(resolved, interval="1h", limit=500)
    except Exception as exc:
        if is_binance_geo_block(exc):
            return snapshot
        raise
    if not klines:
        return snapshot
    db.upsert_spot_klines(conn, int(token_row["id"]), klines, interval="1h")
    if snapshot.get("price") is None:
        snapshot["price"] = float(klines[-1][4])
    if snapshot.get("volume_24h") is None:
        snapshot["volume_24h"] = float(klines[-1][5])
    if not snapshot.get("listing_cex"):
        snapshot["listing_cex"] = 1
    return snapshot


def _is_graduated_alpha_style(token_row) -> bool:
    return (
        "graduated_spot" in token_row.keys()
        and int(token_row["graduated_spot"] or 0) == 1
        and not token_row["is_spot_only"]
    )


def collect_spot_only_snapshot(
    db: Database,
    client: BinanceClient,
    token_row,
    captured_at: str,
    *,
    conn=None,
    fallback: FuturesFallback | None = None,
) -> dict[str, Any]:
    spot_pair = (token_row["spot_pair"] or f"{token_row['symbol']}USDT").upper()
    catalog_ok = client.spot_exchange_catalog_available()
    trading_pairs = client.load_spot_trading_pairs() if catalog_ok else set()
    resolved = resolve_collectible_spot_pair(
        token_row, trading_pairs, catalog_available=catalog_ok
    )
    if not resolved:
        raise SpotPairNotListed(
            f"{token_row['symbol']}: spot pair {spot_pair} not listed on Binance yet"
        )
    spot_pair = resolved
    token_id = int(token_row["id"])
    klines = client.fetch_spot_klines(spot_pair, interval="1h", limit=500)
    if not klines:
        raise ValueError("Empty spot kline response")
    fut_symbol = spot_base_from_pair(spot_pair)
    has_futures = client.has_futures(fut_symbol)
    catalog_missing = has_futures is None
    if catalog_missing:
        def _prev_futures(c):
            prev_snap = c.execute(
                """
                SELECT has_futures FROM snapshots
                WHERE token_id = ? ORDER BY captured_at DESC LIMIT 1
                """,
                (token_id,),
            ).fetchone()
            return bool(prev_snap and prev_snap["has_futures"] == 1)

        if conn is not None:
            has_futures = _prev_futures(conn)
        else:
            with db.connect() as inner:
                has_futures = _prev_futures(inner)
        if not has_futures and not db.uses_turso:
            client._futures_symbols = None
            retry = client.has_futures(fut_symbol)
            if retry is not None:
                has_futures = retry
    funding_data = (
        client.get_futures_funding(fut_symbol, include_settled_rate=True)
        if has_futures
        else None
    )

    def _write(c):
        previous_funding = db.get_previous_funding_fields(c, token_id) if has_futures and not db.uses_turso else {}
        db.upsert_spot_klines(c, token_id, klines, interval="1h")
        price = float(klines[-1][4]) if klines else None
        volume = float(klines[-1][5]) if klines else None
        snapshot = {
            "token_id": token_id,
            "captured_at": captured_at,
            "price": price,
            "volume_24h": volume,
            "listing_cex": 1,
            "has_futures": 1 if has_futures else 0,
        }
        if funding_data:
            funding = funding_data or {}
            snapshot.update(
                {
                    "funding_rate": parse_float(funding.get("funding_rate")),
                    "last_funding_rate": parse_float(funding.get("last_funding_rate")),
                    "funding_interval_hours": parse_int(funding.get("funding_interval_hours")),
                    "next_funding_time": funding.get("next_funding_time"),
                    "futures_open_interest": parse_float(funding.get("futures_open_interest")),
                    "futures_ls_account_ratio": parse_float(funding.get("futures_ls_account_ratio")),
                    "futures_ls_position_ratio": parse_float(funding.get("futures_ls_position_ratio")),
                }
            )
        if not db.uses_turso:
            snapshot = apply_funding_fallback(snapshot, previous_funding)
        elif catalog_missing:
            snapshot["snapshot_source"] = "live_no_futures_catalog"
            if not has_futures:
                snapshot["has_futures"] = None
        if fallback:
            fallback.supplement(snapshot, fut_symbol, catalog_ok=not catalog_missing)
        db.insert_snapshot(c, snapshot)
        db.mark_token_collected(c, token_id, captured_at)
        return snapshot

    if conn is not None:
        return _write(conn)
    with db.connect() as inner:
        return _write(inner)


def fetch_snapshot_for_token(
    db: Database,
    config: dict[str, Any],
    token_id: int,
    client: BinanceClient | None = None,
) -> dict[str, Any]:
    owns_client = client is None
    client = client or BinanceClient(config)
    captured_at = now_iso()

    try:
        with db.connect() as conn:
            token = db.get_token_by_id(conn, token_id)
            if not token:
                raise ValueError(f"代币 id={token_id} 不存在")

        client.load_futures_symbols()
        client.load_funding_intervals()
        client.load_premium_index()
        client.load_spot_onboard_dates()

        # Spot-price mode: Binance spot klines (+ futures if listed).
        # Default graduates keep Alpha dynamic-info; set is_spot_only=1 per token when
        # Dynamic Info price stalls after graduation (e.g. FOGO).
        if int(token["is_spot_only"] or 0) == 1:
            with db.connect() as conn:
                return collect_spot_only_snapshot(
                    db, client, token, captured_at, conn=conn
                )

        raw_token_list = client.fetch_token_list()
        list_by_alpha = {item["alphaId"]: item for item in raw_token_list}
        client.load_futures_symbols()
        client.load_funding_intervals()
        client.load_premium_index()
        client.load_spot_onboard_dates()
        list_data = list_data_for_token(list_by_alpha, token, raw_token_list)
        try:
            dynamic_data = client.fetch_dynamic_info(
                token["chain_id"], token["contract_address"]
            )
            fut_symbol = futures_lookup_symbol(token, list_data)
            has_futures = client.has_futures(fut_symbol)
            funding_data = (
                client.get_futures_funding(fut_symbol) if has_futures else None
            )

            with db.connect() as conn:
                previous_funding = (
                    db.get_previous_funding_fields(conn, token_id)
                    if has_futures
                    else {}
                )
                snapshot = build_snapshot(
                    token,
                    list_data,
                    dynamic_data,
                    has_futures,
                    captured_at,
                    funding_data,
                    previous_funding,
                )
                if _is_graduated_alpha_style(token):
                    snapshot = enrich_graduated_with_spot_klines(
                        db, client, token, snapshot, conn
                    )
                db.insert_snapshot(conn, snapshot)
                db.mark_token_collected(conn, token_id, captured_at)
                update_token_listing_dates(
                    db,
                    conn,
                    token_id,
                    symbol=fut_symbol,
                    list_data=list_data,
                    snapshot=snapshot,
                    client=client,
                    captured_at=captured_at,
                )
                return snapshot
        except Exception as exc:
            if _is_graduated_alpha_style(token):
                logger.info(
                    "Graduated %s Alpha snapshot failed, using spot fallback: %s",
                    token["symbol"],
                    exc,
                )
                with db.connect() as conn:
                    return collect_spot_only_snapshot(
                        db, client, token, captured_at, conn=conn
                    )
            raise
    finally:
        if owns_client:
            client.close()


def backfill_latest_funding(
    db: Database,
    config: dict[str, Any],
    *,
    client: BinanceClient | None = None,
) -> int:
    """Fill missing funding fields on latest snapshots for futures-listed tokens."""
    owns_client = client is None
    client = client or BinanceClient(config)
    updated = 0
    try:
        client.load_futures_symbols()
        client.load_funding_intervals()
        client.load_premium_index()
        with db.connect() as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.symbol, s.captured_at,
                       s.funding_rate, s.last_funding_rate, s.funding_interval_hours, s.next_funding_time,
                       s.futures_open_interest, s.futures_ls_account_ratio, s.futures_ls_position_ratio
                FROM tokens t
                JOIN snapshots s ON s.token_id = t.id
                JOIN (
                    SELECT token_id, MAX(captured_at) AS max_captured_at
                    FROM snapshots GROUP BY token_id
                ) latest ON latest.token_id = s.token_id
                       AND latest.max_captured_at = s.captured_at
                WHERE s.has_futures = 1
                  AND (
                        s.funding_rate IS NULL
                     OR s.last_funding_rate IS NULL
                     OR s.funding_interval_hours IS NULL
                  )
                """
            ).fetchall()

        for row in rows:
            try:
                funding = client.get_futures_funding(row["symbol"], include_settled_rate=True)
                if not funding:
                    continue
                with db.connect() as conn:
                    previous = db.get_previous_funding_fields(conn, row["id"])
                    merged = apply_funding_fallback(
                        {
                            "has_futures": 1,
                            "funding_rate": parse_float(funding.get("funding_rate")),
                            "last_funding_rate": parse_float(funding.get("last_funding_rate")),
                            "funding_interval_hours": parse_int(
                                funding.get("funding_interval_hours")
                            ),
                            "next_funding_time": funding.get("next_funding_time"),
                            "futures_open_interest": parse_float(
                                funding.get("futures_open_interest")
                            ),
                            "futures_ls_account_ratio": parse_float(
                                funding.get("futures_ls_account_ratio")
                            ),
                            "futures_ls_position_ratio": parse_float(
                                funding.get("futures_ls_position_ratio")
                            ),
                        },
                        previous or dict(row),
                    )
                    conn.execute(
                        """
                        UPDATE snapshots
                        SET funding_rate = ?,
                            last_funding_rate = ?,
                            funding_interval_hours = ?,
                            next_funding_time = COALESCE(?, next_funding_time),
                            futures_open_interest = COALESCE(?, futures_open_interest),
                            futures_ls_account_ratio = COALESCE(?, futures_ls_account_ratio),
                            futures_ls_position_ratio = COALESCE(?, futures_ls_position_ratio)
                        WHERE token_id = ? AND captured_at = ?
                        """,
                        (
                            merged.get("funding_rate"),
                            merged.get("last_funding_rate"),
                            merged.get("funding_interval_hours"),
                            merged.get("next_funding_time"),
                            merged.get("futures_open_interest"),
                            merged.get("futures_ls_account_ratio"),
                            merged.get("futures_ls_position_ratio"),
                            row["id"],
                            row["captured_at"],
                        ),
                    )
                updated += 1
            except Exception as exc:
                logger.warning("Funding backfill failed %s: %s", row["symbol"], exc)
        return updated
    finally:
        if owns_client:
            client.close()


def backfill_spot_only_has_futures(
    db: Database,
    config: dict[str, Any],
    *,
    client: BinanceClient | None = None,
) -> dict[str, int]:
    """Correct stale has_futures=0 on spot-only snapshots when Binance USDT perp exists."""
    owns_client = client is None
    client = client or BinanceClient(config)
    stats = {"checked": 0, "corrected": 0, "no_futures": 0, "errors": 0}
    try:
        futures_symbols = client.load_futures_symbols()
        if futures_symbols is None:
            logger.warning(
                "Cannot backfill spot has_futures — futures exchangeInfo unavailable"
            )
            return stats
        client.load_funding_intervals()
        client.load_premium_index()

        with db.connect() as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.symbol, t.spot_pair, s.captured_at, s.has_futures,
                       s.price, s.volume_24h, s.listing_cex,
                       s.funding_rate, s.last_funding_rate, s.funding_interval_hours,
                       s.next_funding_time, s.futures_open_interest,
                       s.futures_ls_account_ratio, s.futures_ls_position_ratio
                FROM tokens t
                JOIN snapshots s ON s.token_id = t.id
                JOIN (
                    SELECT token_id, MAX(captured_at) AS max_captured_at
                    FROM snapshots GROUP BY token_id
                ) latest ON latest.token_id = s.token_id
                       AND latest.max_captured_at = s.captured_at
                WHERE t.is_spot_only = 1
                  AND COALESCE(s.has_futures, 0) = 0
                """
            ).fetchall()

        for row in rows:
            stats["checked"] += 1
            base = spot_base_from_pair(row["spot_pair"] or f"{row['symbol']}USDT")
            if f"{base}USDT" not in futures_symbols:
                stats["no_futures"] += 1
                continue
            try:
                funding = client.get_futures_funding(base, include_settled_rate=True) or {}
                merged = apply_funding_fallback(
                    {
                        "has_futures": 1,
                        "funding_rate": parse_float(funding.get("funding_rate")),
                        "last_funding_rate": parse_float(funding.get("last_funding_rate")),
                        "funding_interval_hours": parse_int(funding.get("funding_interval_hours")),
                        "next_funding_time": funding.get("next_funding_time"),
                        "futures_open_interest": parse_float(funding.get("futures_open_interest")),
                        "futures_ls_account_ratio": parse_float(
                            funding.get("futures_ls_account_ratio")
                        ),
                        "futures_ls_position_ratio": parse_float(
                            funding.get("futures_ls_position_ratio")
                        ),
                    },
                    dict(row),
                )
                with db.connect() as conn:
                    conn.execute(
                        """
                        UPDATE snapshots
                        SET has_futures = 1,
                            funding_rate = ?,
                            last_funding_rate = ?,
                            funding_interval_hours = ?,
                            next_funding_time = COALESCE(?, next_funding_time),
                            futures_open_interest = COALESCE(?, futures_open_interest),
                            futures_ls_account_ratio = COALESCE(?, futures_ls_account_ratio),
                            futures_ls_position_ratio = COALESCE(?, futures_ls_position_ratio)
                        WHERE token_id = ? AND captured_at = ?
                        """,
                        (
                            merged.get("funding_rate"),
                            merged.get("last_funding_rate"),
                            merged.get("funding_interval_hours"),
                            merged.get("next_funding_time"),
                            merged.get("futures_open_interest"),
                            merged.get("futures_ls_account_ratio"),
                            merged.get("futures_ls_position_ratio"),
                            row["id"],
                            row["captured_at"],
                        ),
                    )
                    fut_iso = client.get_futures_onboard_iso(base) or row["captured_at"]
                    db.set_listing_date_if_empty(
                        conn, int(row["id"]), "futures_listed_at", fut_iso
                    )
                stats["corrected"] += 1
            except Exception as exc:
                stats["errors"] += 1
                logger.warning("Spot futures backfill failed %s: %s", row["symbol"], exc)
        return stats
    finally:
        if owns_client:
            client.close()


def fetch_snapshots(
    config_path: Path | None = None, skip_events: bool = False, *, stats_out: dict | None = None,
    repair: bool = False,
) -> int:
    config = load_config(config_path)
    db = get_db(config)
    collector_cfg = config.get("collector") or {}
    cycle_timeout_minutes = float(collector_cfg.get("cycle_timeout_minutes", 12))
    abort_consecutive = int(collector_cfg.get("abort_consecutive_failures", 20))
    abort_error_rate = float(collector_cfg.get("abort_error_rate", 0.6))
    abort_min_attempts = int(collector_cfg.get("abort_min_attempts", 30))
    cycle_t0 = time.monotonic()
    deadline: float | None = None

    def _collection_body() -> int:
        nonlocal deadline
        cloud = is_serverless_mode(config)
        synced = 0 if repair else sync_token_list(config_path)
        client = BinanceClient(config)
        client.load_spot_onboard_dates()
        spot_ok = not cloud or client.spot_exchange_catalog_available()
        if not repair and spot_ok:
            try:
                spot_stats = sync_spot_universe(config_path)
                if spot_stats.get("skipped") != 1:
                    logger.info("Spot universe sync: %s", spot_stats)
            except Exception as exc:
                logger.warning("Spot universe sync skipped: %s", exc)

            with db.connect() as conn:
                tier_updates = refresh_spot_only_tiers(conn, db, config)
                if tier_updates:
                    logger.info("Spot-only tier refresh: updated %s tokens", tier_updates)

        captured_at = now_iso()
        aborted_reason: str | None = None
        try:
            raw_token_list = client.fetch_token_list()
        except Exception as exc:
            logger.warning(
                "Token list fetch failed, continuing with DB-only list metadata: %s", exc
            )
            raw_token_list = []
        list_by_alpha = {item["alphaId"]: item for item in raw_token_list}
        futures_ok = client.load_futures_symbols() is not None
        if not futures_ok:
            logger.warning(
                "Futures exchangeInfo unavailable; preserving prior has_futures per token"
            )
        if futures_ok:
            client.load_funding_intervals()
            client.load_premium_index()

        with db.connect() as conn:
            bootstrap = is_in_bootstrap(conn, db, config)
            due_tokens, stats = select_tokens_for_collection(conn, db, config, bootstrap)
            if not spot_ok:
                before = len(due_tokens)
                due_tokens = [
                    t for t in due_tokens if int(t["is_spot_only"] or 0) == 0
                ]
                deferred = before - len(due_tokens)
                if deferred:
                    logger.warning(
                        "Serverless: deferring %s spot-only tokens "
                        "(api.binance.com REST unavailable, e.g. HTTP 451)",
                        deferred,
                    )
                    stats = dict(stats)
                    stats["due"] = len(due_tokens)
                    stats["deferred_spot_rest"] = deferred
            estimate = estimate_daily_api_calls(due_tokens, config)
            previous_flags = {}
            watched = set()
            if cloud and (not futures_ok or repair):
                watched = {row[0] for row in conn.execute("SELECT token_id FROM watchlist").fetchall()}
            if not futures_ok and cloud:
                # The original due order stays intact within each priority group.
                due_tokens.sort(key=lambda t: (t["is_spot_only"], t["id"] not in watched, t["tier"] > 0))
                previous_flags = {
                    row["id"]: bool(row["flag"])
                    for row in conn.execute("""
                        SELECT t.id, (SELECT has_futures FROM snapshots
                            WHERE token_id = t.id ORDER BY captured_at DESC LIMIT 1) AS flag
                        FROM tokens t WHERE t.tier < 10
                    """).fetchall()
                }

            if repair:
                # Only reobserve gaps when the Mac has direct access. Never edit the
                # earlier cloud observation or substitute today's values into history.
                gaps = {row[0]: row[1] for row in conn.execute("""
                    SELECT t.id, s.has_futures FROM tokens t JOIN snapshots s
                      ON s.token_id = t.id AND s.captured_at = t.last_collected_at
                    WHERE t.tier < 10 AND t.is_spot_only = 0 AND (
                        s.has_futures IS NULL OR (s.has_futures = 1 AND (
                            s.funding_rate IS NULL OR s.futures_open_interest IS NULL OR
                            s.futures_ls_account_ratio IS NULL OR s.futures_ls_position_ratio IS NULL)))
                """).fetchall()} if futures_ok else {}
                alpha = [t for t in db.get_collectible_tokens(conn) if t["id"] in gaps]
                alpha.sort(key=lambda t: (t["id"] not in watched, t["tier"],
                                          gaps[t["id"]] is None, t["last_collected_at"]))
                spot = [t for t in due_tokens if t["is_spot_only"]] if spot_ok else []
                due_tokens = alpha[:15] + spot[:5]
                stats["due"] = len(due_tokens)

        fallback = FuturesFallback() if cloud and not repair else None
        coverage = Counter()
        upcoming = []
        if fallback and not futures_ok:
            upcoming = [futures_lookup_symbol(t, list_data_for_token(list_by_alpha, t, raw_token_list))
                        if not t["is_spot_only"] else "" for t in due_tokens]

        loop_start = time.monotonic()
        deadline = (
            loop_start + (180 if repair else cycle_timeout_minutes * 60.0)
            if cycle_timeout_minutes > 0
            else None
        )

        count = 0
        errors = 0
        consecutive_failures = 0
        deferred_budget = 0
        logger.info(
            "Collection mode: %s | due=%s/%s | est. dynamic calls/day≈%s",
            "bootstrap" if bootstrap else "tiered",
            stats["due"],
            stats["total"],
            estimate["estimated_dynamic_calls_per_day"],
        )

        aborted_reason = evaluate_cycle_abort(
            now_monotonic=time.monotonic(),
            deadline=deadline,
            consecutive_failures=consecutive_failures,
            abort_consecutive=abort_consecutive,
            count=count,
            errors=errors,
            abort_min_attempts=abort_min_attempts,
            abort_error_rate=abort_error_rate,
        )
        if aborted_reason:
            logger.warning(
                "Cycle abort before token loop: reason=%s elapsed=%.1fs",
                aborted_reason,
                time.monotonic() - cycle_t0,
            )

        try:
            if not aborted_reason:
                for index, token in enumerate(due_tokens):
                    aborted_reason = evaluate_cycle_abort(
                        now_monotonic=time.monotonic(),
                        deadline=deadline,
                        consecutive_failures=consecutive_failures,
                        abort_consecutive=abort_consecutive,
                        count=count,
                        errors=errors,
                        abort_min_attempts=abort_min_attempts,
                        abort_error_rate=abort_error_rate,
                    )
                    if aborted_reason:
                        logger.warning(
                            "Cycle abort mid-loop: reason=%s captured=%s errors=%s "
                            "consecutive=%s elapsed=%.1fs",
                            aborted_reason,
                            count,
                            errors,
                            consecutive_failures,
                            time.monotonic() - cycle_t0,
                        )
                        break

                    # Yield a large backlog cleanly before the hard timeout. Untouched
                    # tokens remain due. Never mask an abort or a streak of failures.
                    if (cloud and (count or repair) and not consecutive_failures and deadline
                            and cycle_timeout_minutes >= 5 and time.monotonic() >= deadline - (20 if repair else 120)):
                        deferred_budget = len(due_tokens) - index
                        logger.warning("Cycle budget: leaving %s tokens due", deferred_budget)
                        break

                    if int(token["is_spot_only"] or 0) == 1:
                        try:
                            with db.connect() as conn:
                                spot_snapshot = collect_spot_only_snapshot(
                                    db, client, token, captured_at, conn=conn, fallback=fallback
                                )
                            if cloud:
                                observe(coverage, spot_snapshot)
                                coverage["spot"] += 1
                            count += 1
                            consecutive_failures = 0
                        except SpotPairNotListed as exc:
                            logger.info("Skipped %s", exc)
                        except Exception as exc:
                            if is_binance_geo_block(exc):
                                logger.warning(
                                    "Skipped spot-only %s (Binance REST geo block): %s",
                                    token["symbol"],
                                    exc,
                                )
                                continue
                            errors += 1
                            consecutive_failures += 1
                            logger.warning("Failed spot-only %s: %s", token["symbol"], exc)
                            aborted_reason = evaluate_cycle_abort(
                                now_monotonic=time.monotonic(),
                                deadline=deadline,
                                consecutive_failures=consecutive_failures,
                                abort_consecutive=abort_consecutive,
                                count=count,
                                errors=errors,
                                abort_min_attempts=abort_min_attempts,
                                abort_error_rate=abort_error_rate,
                            )
                            if aborted_reason:
                                logger.warning(
                                    "Cycle abort after failure: reason=%s captured=%s "
                                    "errors=%s consecutive=%s elapsed=%.1fs",
                                    aborted_reason,
                                    count,
                                    errors,
                                    consecutive_failures,
                                    time.monotonic() - cycle_t0,
                                )
                                break
                        continue

                    list_data = list_data_for_token(list_by_alpha, token, raw_token_list)
                    try:
                        dynamic_data = client.fetch_dynamic_info(
                            token["chain_id"],
                            token["contract_address"],
                        )
                        fut_symbol = futures_lookup_symbol(token, list_data)
                        if cloud and not futures_ok:
                            has_futures = previous_flags.get(token["id"]) or None
                        else:
                            has_futures = client.has_futures(fut_symbol)
                        if has_futures is None and not cloud:
                            with db.connect() as conn:
                                prev_snap = conn.execute(
                                    """
                                    SELECT has_futures FROM snapshots
                                    WHERE token_id = ? ORDER BY captured_at DESC LIMIT 1
                                    """,
                                    (token["id"],),
                                ).fetchone()
                            has_futures = bool(prev_snap and prev_snap["has_futures"] == 1)
                        funding_data = (
                            client.get_futures_funding(fut_symbol, include_settled_rate=True)
                            if has_futures and futures_ok
                            else None
                        )
                        with db.connect() as conn:
                            previous_funding = (
                                db.get_previous_funding_fields(conn, token["id"])
                                if has_futures and not cloud
                                else {}
                            )
                            snapshot = build_snapshot(
                                token,
                                list_data,
                                dynamic_data,
                                has_futures,
                                captured_at,
                                funding_data,
                                previous_funding,
                                allow_fallback=not cloud,
                            )
                            if cloud and not futures_ok:
                                snapshot["snapshot_source"] = "live_no_futures_catalog"
                            if fallback:
                                fallback.supplement(snapshot, fut_symbol, catalog_ok=futures_ok,
                                                    upcoming=upcoming[index + 1:index + 51])
                            if _is_graduated_alpha_style(token):
                                snapshot = enrich_graduated_with_spot_klines(
                                    db, client, token, snapshot, conn
                                )
                            if cloud and all(snapshot.get(k) is None for k in ("price", "holders", "top10_pct")):
                                raise ValueError("Empty Alpha observation")
                            db.insert_snapshot(conn, snapshot)
                            db.mark_token_collected(conn, token["id"], captured_at)
                            update_token_listing_dates(
                                db,
                                conn,
                                token["id"],
                                symbol=fut_symbol,
                                list_data=list_data,
                                snapshot=snapshot,
                                client=client,
                                captured_at=captured_at,
                                existing=token if cloud else None,
                            )
                        if cloud:
                            observe(coverage, snapshot)
                        count += 1
                        consecutive_failures = 0
                    except Exception as exc:
                        if _is_graduated_alpha_style(token):
                            try:
                                with db.connect() as conn:
                                    spot_snapshot = collect_spot_only_snapshot(
                                        db, client, token, captured_at, conn=conn, fallback=fallback
                                    )
                                if cloud:
                                    observe(coverage, spot_snapshot)
                                    coverage["spot"] += 1
                                count += 1
                                consecutive_failures = 0
                                logger.info(
                                    "Graduated %s Alpha snapshot failed, spot fallback ok: %s",
                                    token["symbol"],
                                    exc,
                                )
                                continue
                            except SpotPairNotListed as exc:
                                logger.info("Skipped graduated spot fallback %s: %s", token["symbol"], exc)
                                continue
                            except Exception as spot_exc:
                                if is_binance_geo_block(spot_exc):
                                    logger.warning(
                                        "Skipped graduated spot fallback %s (geo block): %s",
                                        token["symbol"],
                                        spot_exc,
                                    )
                                    continue
                                exc = spot_exc
                        if is_binance_geo_block(exc):
                            logger.warning(
                                "Skipped %s after Binance REST geo block: %s",
                                token["symbol"],
                                exc,
                            )
                            continue
                        errors += 1
                        consecutive_failures += 1
                        logger.warning("Failed %s: %s", token["symbol"], exc)
                        aborted_reason = evaluate_cycle_abort(
                            now_monotonic=time.monotonic(),
                            deadline=deadline,
                            consecutive_failures=consecutive_failures,
                            abort_consecutive=abort_consecutive,
                            count=count,
                            errors=errors,
                            abort_min_attempts=abort_min_attempts,
                            abort_error_rate=abort_error_rate,
                        )
                        if aborted_reason:
                            logger.warning(
                                "Cycle abort after failure: reason=%s captured=%s "
                                "errors=%s consecutive=%s elapsed=%.1fs",
                                aborted_reason,
                                count,
                                errors,
                                consecutive_failures,
                                time.monotonic() - cycle_t0,
                            )
                            break

            if not aborted_reason and not repair:
                with db.connect() as conn:
                    grad_stats = graduate_new_alpha_tiers(conn, db, config)
                    if grad_stats.get("graduated"):
                        logger.info(
                            "New Alpha tier graduation: graduated=%s redistributed=%s",
                            grad_stats["graduated"],
                            grad_stats.get("redistributed"),
                        )
                    auto_assign_tiers(conn, db, config)
                    if not cloud:
                        db.backfill_listing_dates_from_snapshots(conn)
                        lifecycle_stats = resolve_all_lifecycle_reasons(conn)
                        if lifecycle_stats.get("total"):
                            logger.info(
                                "Lifecycle reasons: total=%s updated=%s manual=%s unverified=%s",
                                lifecycle_stats["total"],
                                lifecycle_stats["updated"],
                                lifecycle_stats["manual"],
                                lifecycle_stats["unverified"],
                            )
                    else:
                        logger.info(
                            "Lifecycle reasons skipped (serverless); use collector/lifecycle_batch.py daily"
                        )

            if not aborted_reason and not cloud:
                backfilled = backfill_latest_funding(db, config, client=client)
                if backfilled:
                    logger.info("Backfilled funding fields on %s latest snapshots", backfilled)
                spot_futures = backfill_spot_only_has_futures(db, config, client=client)
                if spot_futures["corrected"]:
                    logger.info(
                        "Spot-only has_futures backfill: corrected=%s checked=%s no_futures=%s errors=%s",
                        spot_futures["corrected"],
                        spot_futures["checked"],
                        spot_futures["no_futures"],
                        spot_futures["errors"],
                    )
        finally:
            client.close()
            if fallback:
                fallback.close()

        if stats_out is not None:
            stats_out.update(
                captured_at=captured_at, due=len(due_tokens), captured=count, errors=errors,
                deferred_spot=stats.get("deferred_spot_rest", 0), futures_ok=futures_ok,
                spot_ok=spot_ok, abort=aborted_reason, synced=synced, deferred_budget=deferred_budget,
                coverage=dict(coverage),
                fallback_errors=fallback.errors if fallback else 0,
                fallback_limited=fallback.limited if fallback else 0,
                degraded=bool(not spot_ok or not futures_ok or (not synced and not repair)
                              or count < len(due_tokens) or coverage["unknown"]
                              or coverage["complete_core"] < coverage["contracts"]
                              or coverage[POSITION] < coverage["contracts"]),
            )

        if aborted_reason:
            if not repair:
                record_collector_abort(aborted_reason, count, errors, config_path)
            logger.warning(
                "Captured %s snapshots (%s errors) at %s (aborted: %s, elapsed=%.1fs)",
                count,
                errors,
                captured_at,
                aborted_reason,
                time.monotonic() - cycle_t0,
            )
            return count

        if not skip_events:
            try:
                run_event_detection(config_path)
            except Exception as exc:
                logger.warning("Event detection skipped: %s", exc)
            score_all_tokens(config_path)
            from scorer.futures_probability import score_futures_probability

            try:
                score_futures_probability(config_path)
            except Exception as exc:
                logger.warning("Futures probability scoring skipped: %s", exc)

            if not is_serverless_mode(config):
                from scorer.backtest_runner import run_daily_backtests

                try:
                    bt = run_daily_backtests(config_path)
                    if bt.get("ran"):
                        logger.info("Daily backtests ran: %s", ", ".join(bt["ran"]))
                except Exception as exc:
                    logger.warning("Backtest skipped: %s", exc)

                from collector.note_reminders import run_note_reminders_safe

                run_note_reminders_safe(config_path)
            else:
                logger.info(
                    "Daily backtests and note reminders skipped (serverless collect job)"
                )

        logger.info("Captured %s snapshots (%s errors) at %s", count, errors, captured_at)
        return count

    with collection_cycle():
        return _collection_body()


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch token snapshots from Binance APIs")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--skip-events", action="store_true")
    parser.add_argument(
        "--backfill-funding",
        action="store_true",
        help="Only backfill missing funding fields on latest futures snapshots",
    )
    parser.add_argument(
        "--backfill-spot-futures",
        action="store_true",
        help="Correct stale has_futures=0 on spot-only tokens that have Binance USDT perp",
    )
    parser.add_argument("--token-id", type=int, default=None, help="Fetch a single token by id")
    args = parser.parse_args()

    if args.backfill_funding:
        config = load_config(args.config)
        db = get_db(config)
        count = backfill_latest_funding(db, config)
        logger.info("Backfilled funding fields on %s latest snapshots", count)
        return

    if args.backfill_spot_futures:
        config = load_config(args.config)
        db = get_db(config)
        stats = backfill_spot_only_has_futures(db, config)
        logger.info("Spot-only has_futures backfill: %s", stats)
        return

    if args.token_id is not None:
        config = load_config(args.config)
        db = get_db(config)
        snapshot = fetch_snapshot_for_token(db, config, args.token_id)
        logger.info(
            "Captured snapshot for token_id=%s at %s",
            args.token_id,
            snapshot["captured_at"],
        )
        return

    fetch_snapshots(args.config, skip_events=args.skip_events)


if __name__ == "__main__":
    main()

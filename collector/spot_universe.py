from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from collector.tier_manager import (
    refresh_spot_only_tiers,
    spot_tier_bootstrap_until,
    spot_top_tier_locked_count,
    spot_collectible_limit,
    spot_auto_archive_excess,
    steady_tier_for_spot_universe,
)
from collector.binance_announcements import (
    fetch_and_cache_announcements,
    search_cached_announcements,
)
from collector.client import BinanceClient
from db.chain_utils import normalize_contract_address
from db.models import SPOT_CHAIN_ID, get_db, load_config, onboard_ms_to_iso
from db.timezone import APP_TZ, now_datetime, now_iso

COINGECKO_MARKETS_URL = "https://api.coingecko.com/api/v3/coins/markets"
LISTING_TITLE_RE = re.compile(r"\b([A-Z0-9]{2,15})\b")
PAREN_SYMBOL_RE = re.compile(r"\(([A-Z0-9]{2,15})\)")
PAIR_SLASH_RE = re.compile(
    r"\b([A-Z0-9]{2,15})/(USDT|USDC|FDUSD|USD|EUR|JPY|TRY|BTC|ETH|BNB)\b",
    re.I,
)
QUOTE_SUFFIXES = (
    "USDT",
    "USDC",
    "FDUSD",
    "USD",
    "EUR",
    "JPY",
    "TRY",
    "BTC",
    "ETH",
    "BNB",
    "BRL",
    "GBP",
    "AUD",
)
USD_QUOTE_SUFFIXES = ("USDT", "USDC", "FDUSD")
SKIP_SYMBOLS = {
    "USDT",
    "USD",
    "USDC",
    "FDUSD",
    "BUSD",
    "TUSD",
    "DAI",
    "TRY",
    "EUR",
    "GBP",
    "BRL",
    "THE",
    "AND",
    "FOR",
    "BINANCE",
    "SPOT",
    "MARGIN",
    "WITH",
    "TAG",
    "SEED",
    "LIST",
    "WILL",
    "APPLIED",
    "LABEL",
    "TRADING",
    "OPEN",
    "PAIRS",
}


def spot_quote_from_pair(
    pair: str,
    pair_assets: dict[str, dict[str, str]] | None = None,
) -> str | None:
    sym = (pair or "").upper()
    if pair_assets and sym in pair_assets:
        quote = pair_assets[sym].get("quote")
        return str(quote).upper() if quote else None
    for suffix in sorted(QUOTE_SUFFIXES, key=len, reverse=True):
        if sym.endswith(suffix) and len(sym) > len(suffix):
            return suffix
    return None


def is_usd_quoted_pair(
    pair: str,
    pair_assets: dict[str, dict[str, str]] | None = None,
) -> bool:
    quote = spot_quote_from_pair(pair, pair_assets)
    return quote in USD_QUOTE_SUFFIXES


def is_spot_pool_skip_symbol(symbol: str) -> bool:
    return (symbol or "").strip().upper() in SKIP_SYMBOLS


def spot_base_from_pair(
    pair: str,
    pair_assets: dict[str, dict[str, str]] | None = None,
) -> str | None:
    symbol = pair.upper()
    if pair_assets and symbol in pair_assets:
        base = pair_assets[symbol].get("base")
        return str(base).upper() if base else None
    for suffix in sorted(QUOTE_SUFFIXES, key=len, reverse=True):
        if symbol.endswith(suffix):
            return symbol[: -len(suffix)]
    return None


def preferred_spot_pair(base: str, trading_pairs: set[str]) -> str | None:
    """Prefer USDT/USDC/FDUSD pairs so spot kline price is USD-denominated."""
    sym = base.upper()
    if is_spot_pool_skip_symbol(sym):
        return None
    for quote in USD_QUOTE_SUFFIXES:
        pair = f"{sym}{quote}"
        if pair in trading_pairs:
            return pair
    return None


def best_spot_pair(symbol: str, pairs: list[str], trading_pairs: set[str]) -> str:
    """Pick the best spot pair: listed USD quote first, else USDT for pre-listing."""
    sym = symbol.upper()
    if is_spot_pool_skip_symbol(sym):
        return f"{sym}USDT"
    normalized = [str(p).upper() for p in pairs if p]
    if not normalized:
        normalized = [f"{sym}USDT"]
    listed = [p for p in normalized if p in trading_pairs and is_usd_quoted_pair(p)]
    if listed:
        return preferred_spot_pair(sym, set(listed)) or listed[0]
    for quote in USD_QUOTE_SUFFIXES:
        pair = f"{sym}{quote}"
        if pair in normalized:
            return pair
    return f"{sym}USDT"


def spot_pair_matches_symbol(
    symbol: str,
    spot_pair: str,
    pair_assets: dict[str, dict[str, str]] | None = None,
) -> bool:
    """Whether a spot pair's base asset exactly matches the token symbol."""
    base = spot_base_from_pair(spot_pair, pair_assets)
    return base == (symbol or "").upper()


def resolve_collectible_spot_pair(
    token_row,
    trading_pairs: set[str],
    *,
    catalog_available: bool = True,
) -> str | None:
    """Return a Binance spot pair we can fetch klines for, or None if not listed yet."""
    symbol = (token_row["symbol"] or "").upper()
    if is_spot_pool_skip_symbol(symbol):
        return None
    stored = (token_row["spot_pair"] or f"{symbol}USDT").upper()
    if not catalog_available:
        if is_usd_quoted_pair(stored):
            return stored
        fallback = f"{symbol}USDT"
        return fallback if is_usd_quoted_pair(fallback) else None
    if stored in trading_pairs and is_usd_quoted_pair(stored):
        return stored
    return preferred_spot_pair(symbol, trading_pairs)


def cleanup_invalid_spot_pool_tokens(
    conn: sqlite3.Connection,
    db,
    *,
    trading_pairs: set[str] | None = None,
    pair_assets: dict[str, dict[str, str]] | None = None,
) -> int:
    """Archive spot-only rows that use invalid bases, quotes, or pairs."""
    rows = conn.execute(
        """
        SELECT id, symbol, spot_pair
        FROM tokens
        WHERE COALESCE(is_spot_only, 0) = 1
          AND source_type = 'spot_universe'
          AND tier < 10
        """
    ).fetchall()
    archived = 0
    for row in rows:
        sym = (row["symbol"] or "").upper()
        pair = (row["spot_pair"] or "").upper()
        if (
            not is_spot_pool_skip_symbol(sym)
            and is_usd_quoted_pair(pair, pair_assets)
            and spot_pair_matches_symbol(sym, pair, pair_assets)
            and (trading_pairs is None or pair in trading_pairs)
        ):
            continue
        if is_spot_pool_skip_symbol(sym):
            reason = "stablecoin_or_fiat_base"
        elif not is_usd_quoted_pair(pair, pair_assets):
            reason = "non_usd_quote"
        elif not spot_pair_matches_symbol(sym, pair, pair_assets):
            reason = "base_symbol_mismatch"
        else:
            reason = "spot_pair_not_trading"
        token_id = int(row["id"])
        db.set_token_tier(conn, token_id, 10, locked=False)
        conn.execute(
            """
            UPDATE spot_universe_candidates
            SET status = 'skipped',
                skip_reason = ?,
                last_checked_at = ?
            WHERE token_id = ?
            """,
            (reason, now_iso(), token_id),
        )
        archived += 1
    return archived


class SpotPairNotListed(Exception):
    """Raised when a spot-only token has no live Binance spot market yet."""


def _spot_base_map(client: BinanceClient) -> tuple[set[str], dict[str, str]]:
    pair_assets = client.load_spot_pair_assets()
    trading_pairs = set(pair_assets.keys()) or client.load_spot_trading_pairs()
    base_to_pair: dict[str, str] = {}
    for pair in sorted(trading_pairs):
        base = spot_base_from_pair(pair, pair_assets)
        if not base:
            continue
        current = base_to_pair.get(base)
        if current is None or (not current.endswith("USDT") and pair.endswith("USDT")):
            base_to_pair[base] = pair
    return trading_pairs, base_to_pair


def _load_listing_seeds() -> list[dict[str, Any]]:
    path = Path(__file__).resolve().parent.parent / "data" / "spot_listing_seeds.yaml"
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    except Exception as exc:
        print(f"Warning: failed to load listing seeds: {exc}", file=sys.stderr)
        return []
    return data if isinstance(data, list) else []


def _extract_listing_symbols(title: str) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()
    for sym in PAREN_SYMBOL_RE.findall(title):
        token = sym.upper()
        if token in SKIP_SYMBOLS or token in seen:
            continue
        seen.add(token)
        symbols.append(token)
    if symbols:
        return symbols[:3]
    for sym in LISTING_TITLE_RE.findall(title.upper()):
        if sym in SKIP_SYMBOLS or sym in seen:
            continue
        seen.add(sym)
        symbols.append(sym)
    return symbols[:3]


def _extract_spot_pairs(title: str, body: str, *, fallback_symbol: str | None = None) -> list[str]:
    pairs: list[str] = []
    seen: set[str] = set()
    text = f"{title} {body}"
    for base, quote in PAIR_SLASH_RE.findall(text):
        pair = f"{base.upper()}{quote.upper()}"
        if pair not in seen:
            seen.add(pair)
            pairs.append(pair)
    if not pairs and fallback_symbol:
        sym = fallback_symbol.upper()
        for quote in USD_QUOTE_SUFFIXES:
            pair = f"{sym}{quote}"
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
    return pairs


def _parse_listing_time(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _listing_events_from_announcements(
    conn: sqlite3.Connection,
    *,
    since_year: int,
) -> list[dict[str, Any]]:
    year_start = datetime(since_year, 1, 1, tzinfo=APP_TZ)
    events: list[dict[str, Any]] = []
    for ann in search_cached_announcements(conn, keywords=("will list", "listing", "上线")):
        title = ann.get("title") or ""
        lower = title.lower()
        if not any(k in lower for k in ("will list", "listing", "上线")):
            continue
        release_dt = _parse_listing_time(ann.get("release_time"))
        if release_dt is not None and release_dt < year_start:
            continue
        body = ann.get("raw_json") or ""
        for sym in _extract_listing_symbols(title):
            pairs = _extract_spot_pairs(title, body, fallback_symbol=sym)
            events.append(
                {
                    "symbol": sym,
                    "name": sym,
                    "spot_pairs": pairs,
                    "listing_time": ann.get("release_time"),
                    "announcement_code": ann.get("code"),
                    "announcement_title": title,
                    "announcement_url": ann.get("url"),
                    "details": {"source": "announcement"},
                }
            )
    return events


def _listing_events_from_seeds(seeds: list[dict[str, Any]], *, since_year: int) -> list[dict[str, Any]]:
    year_start = datetime(since_year, 1, 1, tzinfo=APP_TZ)
    events: list[dict[str, Any]] = []
    for seed in seeds:
        sym = (seed.get("symbol") or "").upper()
        if not sym:
            continue
        listing_time = seed.get("listing_time")
        listing_dt = _parse_listing_time(listing_time)
        if listing_dt is not None and listing_dt < year_start:
            continue
        pairs = [str(p).upper() for p in (seed.get("spot_pairs") or [f"{sym}USDT"])]
        events.append(
            {
                "symbol": sym,
                "name": seed.get("name") or sym,
                "spot_pairs": pairs,
                "listing_time": listing_time,
                "announcement_code": f"seed:{sym}",
                "announcement_title": seed.get("evidence_title"),
                "announcement_url": seed.get("evidence_url"),
                "details": {"source": "seed", "seed": True},
            }
        )
    return events


def _find_contract_for_symbol(
    conn: sqlite3.Connection,
    symbol: str,
    alpha_by_symbol: dict[str, dict[str, Any]],
) -> tuple[str | None, str | None, str | None]:
    sym = symbol.upper()
    for row in conn.execute(
        """
        SELECT chain_id, contract_address, chain_name, source_type
        FROM tokens
        WHERE UPPER(symbol) = ? AND contract_address != ''
        ORDER BY CASE WHEN offline = 0 THEN 0 ELSE 1 END, id DESC
        LIMIT 1
        """,
        (sym,),
    ).fetchall():
        return row["chain_id"], row["contract_address"], row["chain_name"]
    alpha = alpha_by_symbol.get(sym)
    if alpha:
        return (
            str(alpha.get("chainId") or ""),
            normalize_contract_address(str(alpha.get("chainId") or ""), alpha.get("contractAddress") or ""),
            alpha.get("chainName"),
        )
    return None, None, None


def _upsert_candidate(conn: sqlite3.Connection, payload: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO spot_universe_candidates (
            symbol, name, source_kind, market_cap, market_cap_rank, spot_pair,
            chain_id, contract_address, token_id, announcement_code, announcement_title,
            announcement_url, listing_time, status, skip_reason, last_checked_at,
            next_check_at, details_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(symbol, source_kind, spot_pair) DO UPDATE SET
            name = COALESCE(excluded.name, spot_universe_candidates.name),
            market_cap = COALESCE(excluded.market_cap, spot_universe_candidates.market_cap),
            market_cap_rank = COALESCE(excluded.market_cap_rank, spot_universe_candidates.market_cap_rank),
            chain_id = COALESCE(excluded.chain_id, spot_universe_candidates.chain_id),
            contract_address = COALESCE(excluded.contract_address, spot_universe_candidates.contract_address),
            token_id = COALESCE(excluded.token_id, spot_universe_candidates.token_id),
            announcement_code = COALESCE(excluded.announcement_code, spot_universe_candidates.announcement_code),
            announcement_title = COALESCE(excluded.announcement_title, spot_universe_candidates.announcement_title),
            announcement_url = COALESCE(excluded.announcement_url, spot_universe_candidates.announcement_url),
            listing_time = COALESCE(excluded.listing_time, spot_universe_candidates.listing_time),
            status = excluded.status,
            skip_reason = excluded.skip_reason,
            last_checked_at = excluded.last_checked_at,
            next_check_at = excluded.next_check_at,
            details_json = COALESCE(excluded.details_json, spot_universe_candidates.details_json)
        """,
        (
            payload["symbol"].upper(),
            payload.get("name"),
            payload["source_kind"],
            payload.get("market_cap"),
            payload.get("market_cap_rank"),
            payload.get("spot_pair") or "",
            payload.get("chain_id"),
            payload.get("contract_address"),
            payload.get("token_id"),
            payload.get("announcement_code"),
            payload.get("announcement_title"),
            payload.get("announcement_url"),
            payload.get("listing_time"),
            payload.get("status", "pending"),
            payload.get("skip_reason"),
            payload.get("last_checked_at") or now_iso(),
            payload.get("next_check_at"),
            json.dumps(payload.get("details") or {}, ensure_ascii=False),
        ),
    )


def _ingest_candidate(
    db,
    conn: sqlite3.Connection,
    client: BinanceClient,
    candidate: dict[str, Any],
    *,
    pair_assets: dict[str, dict[str, str]] | None = None,
) -> str:
    symbol = candidate["symbol"].upper()
    if is_spot_pool_skip_symbol(symbol):
        _upsert_candidate(
            conn,
            {
                **candidate,
                "status": "skipped",
                "skip_reason": "stablecoin_or_fiat_base",
            },
        )
        return "skipped_stablecoin"
    pair_assets = pair_assets if pair_assets is not None else client.load_spot_pair_assets()
    trading_pairs = set(pair_assets.keys()) or client.load_spot_trading_pairs() or set()
    spot_pair = best_spot_pair(
        symbol,
        [candidate.get("spot_pair") or f"{symbol}USDT"],
        trading_pairs,
    )
    if not is_usd_quoted_pair(spot_pair, pair_assets):
        _upsert_candidate(
            conn,
            {
                **candidate,
                "spot_pair": spot_pair,
                "status": "skipped",
                "skip_reason": "fiat_quoted_pair",
            },
        )
        return "skipped_fiat_pair"
    if spot_pair in trading_pairs and not spot_pair_matches_symbol(symbol, spot_pair, pair_assets):
        _upsert_candidate(
            conn,
            {
                **candidate,
                "spot_pair": spot_pair,
                "status": "skipped",
                "skip_reason": "base_symbol_mismatch",
            },
        )
        return "skipped_fiat_pair"
    chain_id = candidate.get("chain_id")
    contract = candidate.get("contract_address")
    meta = {
        "spot_pair": spot_pair,
        "spot_source_kind": candidate.get("source_kind"),
        "market_cap_rank": candidate.get("market_cap_rank"),
        "spot_listed_at": candidate.get("listing_time"),
    }

    existing = conn.execute(
        """
        SELECT id, source_type, is_manual, is_spot_only, offline,
               COALESCE(graduated_spot, 0) AS graduated_spot, symbol, spot_pair,
               market_cap_rank, spot_source_kind, spot_listed_at
        FROM tokens WHERE spot_pair = ? LIMIT 1
        """,
        (spot_pair,),
    ).fetchone()
    if not existing and chain_id and contract:
        existing = conn.execute(
            """
            SELECT id, source_type, is_manual, is_spot_only, offline,
                   COALESCE(graduated_spot, 0) AS graduated_spot, symbol, spot_pair,
                   market_cap_rank, spot_source_kind, spot_listed_at
            FROM tokens
            WHERE chain_id = ? AND contract_address = ?
            LIMIT 1
            """,
            (str(chain_id), contract),
        ).fetchone()

    if existing and int(existing["is_manual"] or 0) == 0:
        token_id = int(existing["id"])
        db.tag_spot_universe_metadata(conn, token_id, **meta)
        # Offline Alpha with confirmed spot → try same-row graduation / review
        if int(existing["offline"] or 0) == 1 and int(existing["graduated_spot"] or 0) == 0:
            from collector.alpha_spot_graduation import handle_token_offline_graduation

            refreshed = conn.execute(
                "SELECT * FROM tokens WHERE id = ?", (token_id,)
            ).fetchone()
            if refreshed:
                handle_token_offline_graduation(
                    db,
                    conn,
                    client,
                    refreshed,
                    load_config(),
                    trading_pairs=trading_pairs,
                )
        status = "linked" if int(existing["is_spot_only"] or 0) == 0 else "ingested_spot_only"
        # If already graduated / alpha row, never create a duplicate SPOTONLY
        if int(existing["graduated_spot"] or 0) == 1 or (
            existing["source_type"] == "alpha" and int(existing["is_spot_only"] or 0) == 0
        ):
            status = "linked"
        _upsert_candidate(
            conn,
            {**candidate, "token_id": token_id, "status": status, "skip_reason": None},
        )
        return "linked" if status == "linked" else "ingested_spot_only"

    # Also block new SPOTONLY if another row already owns this symbol as graduated/alpha offline with same pair
    dup = conn.execute(
        """
        SELECT id FROM tokens
        WHERE UPPER(symbol) = ?
          AND (COALESCE(graduated_spot, 0) = 1 OR (source_type = 'alpha' AND offline = 1))
          AND (spot_pair = ? OR spot_pair IS NULL OR spot_pair = '')
        LIMIT 1
        """,
        (symbol, spot_pair),
    ).fetchone()
    if dup:
        token_id = int(dup["id"])
        db.tag_spot_universe_metadata(conn, token_id, **meta)
        _upsert_candidate(
            conn,
            {**candidate, "token_id": token_id, "status": "linked", "skip_reason": None},
        )
        return "linked"

    dynamic = None
    if chain_id and contract and str(chain_id) != SPOT_CHAIN_ID:
        try:
            dynamic = client.fetch_dynamic_info(str(chain_id), contract)
        except Exception:
            dynamic = None

    if dynamic:
        alpha_id = f"SPOT:{symbol}:{chain_id}:{contract[:12]}"
        token_id = db.upsert_token(
            conn,
            {
                "alpha_id": alpha_id,
                "symbol": symbol,
                "name": candidate.get("name") or symbol,
                "chain_id": str(chain_id),
                "chain_name": candidate.get("chain_name"),
                "contract_address": contract,
                "offline": 0,
                "source_type": "spot_universe",
                "is_stock": 0,
                "is_manual": 0,
                "tier": 3,
                "tier_locked": 0,
                "is_spot_only": 0,
                **meta,
            },
        )
        _upsert_candidate(
            conn,
            {**candidate, "token_id": token_id, "status": "ingested_full", "skip_reason": None},
        )
        return "ingested_full"

    alpha_id = f"SPOTONLY:{symbol}:{spot_pair}"
    config = load_config()
    until = spot_tier_bootstrap_until(conn, db)
    if until is None or now_datetime() < until:
        spot_tier = 1
    else:
        spot_tier = steady_tier_for_spot_universe(
            candidate.get("market_cap_rank"),
            candidate.get("source_kind"),
            top_locked=spot_top_tier_locked_count(config),
            collectible_limit=spot_collectible_limit(config),
            auto_archive_excess=spot_auto_archive_excess(config),
        )
    token_id = db.upsert_token(
        conn,
        {
            "alpha_id": alpha_id,
            "symbol": symbol,
            "name": candidate.get("name") or symbol,
            "chain_id": SPOT_CHAIN_ID,
            "chain_name": "Binance Spot",
            "contract_address": spot_pair,
            "offline": 0,
            "source_type": "spot_universe",
            "is_stock": 0,
            "is_manual": 0,
            "tier": spot_tier,
            "tier_locked": 0,
            "is_spot_only": 1,
            **meta,
        },
    )
    _upsert_candidate(
        conn,
        {**candidate, "token_id": token_id, "status": "ingested_spot_only", "skip_reason": None},
    )
    return "ingested_spot_only"


def _ingest_listing_event(
    db,
    conn: sqlite3.Connection,
    client: BinanceClient,
    event: dict[str, Any],
    *,
    trading_pairs: set[str],
    pair_assets: dict[str, dict[str, str]],
    alpha_by_symbol: dict[str, dict[str, Any]],
    include_year: int,
    stats: dict[str, int],
    stat_keys: set[str],
) -> None:
    symbol = event["symbol"].upper()
    chain_id, contract, chain_name = _find_contract_for_symbol(conn, symbol, alpha_by_symbol)
    pairs = [str(p).upper() for p in (event.get("spot_pairs") or [f"{symbol}USDT"])]
    pair = best_spot_pair(symbol, pairs, trading_pairs)
    if pair in trading_pairs:
        source_kind = "spot_listing_2026"
        stats["listing_2026_candidates"] += 1
    else:
        source_kind = "pre_listing_announcement"
        stats["announcement_candidates"] += 1
    payload = {
        "symbol": symbol,
        "name": event.get("name") or symbol,
        "source_kind": source_kind,
        "spot_pair": pair,
        "chain_id": chain_id,
        "contract_address": contract,
        "chain_name": chain_name,
        "announcement_code": event.get("announcement_code"),
        "announcement_title": event.get("announcement_title"),
        "announcement_url": event.get("announcement_url"),
        "listing_time": event.get("listing_time"),
        "details": {
            **(event.get("details") or {}),
            "include_year": include_year,
            "pair_listed": pair in trading_pairs,
        },
    }
    result = _ingest_candidate(db, conn, client, payload, pair_assets=pair_assets)
    if result in stat_keys:
        stats[result] += 1


def fetch_coingecko_top_market(config: dict[str, Any], *, limit: int = 200) -> list[dict[str, Any]]:
    cfg = config.get("spot_universe") or {}
    if not cfg.get("enabled", True):
        return []
    try:
        from collector.binance_announcements import _client

        with _client(config) as client:
            resp = client.get(
                COINGECKO_MARKETS_URL,
                params={
                    "vs_currency": "usd",
                    "order": "market_cap_desc",
                    "per_page": min(limit, 250),
                    "page": 1,
                    "sparkline": "false",
                },
            )
            resp.raise_for_status()
            return resp.json()
    except Exception:
        return []


def sync_spot_universe(config_path=None) -> dict[str, int]:
    config = load_config(config_path)
    cfg = config.get("spot_universe") or {}
    if not cfg.get("enabled", True):
        return {"skipped": 1}

    db = get_db(config)
    client = BinanceClient(config)
    seeds = _load_listing_seeds()
    stats = {
        "market_cap_candidates": 0,
        "listing_2026_candidates": 0,
        "announcement_candidates": 0,
        "seed_candidates": len(seeds),
        "new_listing_candidates": 0,
        "ingested_full": 0,
        "ingested_spot_only": 0,
        "linked": 0,
        "skipped_stablecoin": 0,
        "skipped_fiat_pair": 0,
        "archived_invalid": 0,
    }
    stat_keys = set(stats.keys())
    try:
        fetch_and_cache_announcements(
            config,
            page_size=int(cfg.get("announcement_page_size", 100)),
            max_pages=10,
        )
        with db.connect() as conn:
            ann_count = conn.execute("SELECT COUNT(*) FROM binance_announcement_cache").fetchone()[0]
        if ann_count == 0:
            print(
                "Warning: Binance announcement cache empty (CMS API may be blocked); "
                "2026 listing detection will rely on listing seeds and spot pair sync.",
                file=sys.stderr,
            )
        spot_pair_assets = client.load_spot_pair_assets()
        trading_pairs, spot_bases = _spot_base_map(client)
        raw_alpha = client.fetch_token_list()
        alpha_by_symbol = {
            (item.get("symbol") or item.get("name") or "").upper(): item
            for item in raw_alpha
            if item.get("symbol") or item.get("name")
        }

        catalog_ok = client.spot_exchange_catalog_available()
        with db.connect() as conn:
            if catalog_ok:
                stats["archived_invalid"] = cleanup_invalid_spot_pool_tokens(
                    conn,
                    db,
                    trading_pairs=trading_pairs,
                    pair_assets=spot_pair_assets,
                )
            else:
                print(
                    "Warning: spot exchangeInfo unavailable; skipping invalid spot-pool cleanup",
                    file=sys.stderr,
                )
            rank_limit = int(cfg.get("market_cap_rank_limit", 200))
            if cfg.get("market_cap_source", "coingecko") == "coingecko":
                for item in fetch_coingecko_top_market(config, limit=rank_limit):
                    sym = (item.get("symbol") or "").upper()
                    if is_spot_pool_skip_symbol(sym):
                        continue
                    spot_pair = preferred_spot_pair(sym, trading_pairs)
                    if not spot_pair:
                        continue
                    chain_id, contract, chain_name = _find_contract_for_symbol(conn, sym, alpha_by_symbol)
                    payload = {
                        "symbol": sym,
                        "name": item.get("name") or sym,
                        "source_kind": "market_cap_top200",
                        "market_cap": item.get("market_cap"),
                        "market_cap_rank": item.get("market_cap_rank"),
                        "spot_pair": spot_pair,
                        "chain_id": chain_id,
                        "contract_address": contract,
                        "chain_name": chain_name,
                        "listing_time": None,
                        "details": {"coingecko_id": item.get("id")},
                    }
                    stats["market_cap_candidates"] += 1
                    result = _ingest_candidate(db, conn, client, payload, pair_assets=spot_pair_assets)
                    if result in stat_keys:
                        stats[result] += 1

            include_year = int(cfg.get("include_listing_year", 2026))
            listing_events = _listing_events_from_announcements(conn, since_year=include_year)
            listing_events.extend(_listing_events_from_seeds(seeds, since_year=include_year))

            seen_event_keys: set[tuple[str, str]] = set()
            for event in listing_events:
                sym = event["symbol"].upper()
                if is_spot_pool_skip_symbol(sym):
                    continue
                pairs = event.get("spot_pairs") or [f"{sym}USDT"]
                best = best_spot_pair(sym, pairs, trading_pairs)
                if not is_usd_quoted_pair(best, spot_pair_assets):
                    continue
                key = (sym, best)
                if key in seen_event_keys:
                    continue
                seen_event_keys.add(key)
                _ingest_listing_event(
                    db,
                    conn,
                    client,
                    {**event, "spot_pairs": [best]},
                    trading_pairs=trading_pairs,
                    pair_assets=spot_pair_assets,
                    alpha_by_symbol=alpha_by_symbol,
                    include_year=include_year,
                    stats=stats,
                    stat_keys=stat_keys,
                )

            if cfg.get("detect_new_listings_daily", True):
                prev_raw = conn.execute(
                    "SELECT value FROM app_meta WHERE key = 'spot_universe_known_pairs'"
                ).fetchone()
                prev_pairs = set()
                if prev_raw and prev_raw[0]:
                    try:
                        prev_pairs = set(json.loads(prev_raw[0]))
                    except json.JSONDecodeError:
                        prev_pairs = set()
                current_pairs = set(trading_pairs)
                new_pairs = sorted(current_pairs - prev_pairs) if prev_pairs else []
                for pair in new_pairs:
                    if not is_usd_quoted_pair(pair, spot_pair_assets):
                        continue
                    base = spot_base_from_pair(pair, spot_pair_assets)
                    if not base:
                        continue
                    if is_spot_pool_skip_symbol(base):
                        continue
                    chain_id, contract, chain_name = _find_contract_for_symbol(conn, base, alpha_by_symbol)
                    payload = {
                        "symbol": base,
                        "name": base,
                        "source_kind": "new_listing_detected",
                        "spot_pair": pair,
                        "chain_id": chain_id,
                        "contract_address": contract,
                        "chain_name": chain_name,
                        "listing_time": None,
                    }
                    stats["new_listing_candidates"] += 1
                    result = _ingest_candidate(db, conn, client, payload, pair_assets=spot_pair_assets)
                    if result in stat_keys:
                        stats[result] += 1
                conn.execute(
                    """
                    INSERT INTO app_meta (key, value) VALUES ('spot_universe_known_pairs', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (json.dumps(sorted(current_pairs), ensure_ascii=False),),
                )
            tier_updates = refresh_spot_only_tiers(conn, db, config)
            if tier_updates:
                print(f"Spot-only tier refresh: updated {tier_updates} tokens")
        return stats
    finally:
        client.close()


if __name__ == "__main__":
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    print(sync_spot_universe())

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.alpha_offline import (
    ensure_alpha_offline_baseline,
    handle_alpha_offline_transition,
)
from collector.alpha_spot_graduation import handle_token_offline_graduation
from collector.client import BinanceClient
from collector.tier_manager import auto_assign_tiers
from db.models import get_db, is_serverless_mode, load_config, listing_ms_to_iso, parse_bool_int, parse_int
from db.timezone import APP_TZ, now_datetime, now_iso


def normalize_token(raw: dict, config: dict) -> dict | None:
    if parse_bool_int(raw.get("stockState", False)):
        return None

    filters = config.get("filters") or {}
    alpha_max_age_days = filters.get("alpha_max_age_days", 180)
    listing_time = parse_int(raw.get("listingTime"))

    if listing_time:
        listed = datetime.fromtimestamp(listing_time / 1000, tz=APP_TZ)
        age_days = (now_datetime() - listed).days
        if age_days > alpha_max_age_days:
            return None

    return {
        "alpha_id": raw["alphaId"],
        "symbol": raw.get("symbol") or raw.get("name") or raw["alphaId"],
        "name": raw.get("name"),
        "chain_id": str(raw.get("chainId", "")),
        "chain_name": raw.get("chainName"),
        "contract_address": (raw.get("contractAddress") or "").strip().lower(),
        "listing_time": listing_time,
        "alpha_listed_at": listing_ms_to_iso(listing_time),
        "offline": parse_bool_int(raw.get("offline", False)),
        "source_type": "alpha",
        "is_stock": 0,
        "is_manual": 0,
        "tier": 1,
        "tier_locked": 1,
    }


def _unchanged(prior, token):
    # Match upsert_token's COALESCE semantics. Leave manual and graduated
    # tokens on the original path, which protects their lifecycle flags.
    if not prior or prior["is_manual"] or prior["graduated_spot"]:
        return False
    return all(prior[k] == token[k] for k in (
        "symbol", "chain_id", "contract_address", "chain_name", "offline", "source_type", "is_stock"
    )) and all(token[k] is None or prior[k] == token[k] for k in (
        "name", "listing_time", "alpha_listed_at"
    ))


def sync_token_list(config_path: Path | None = None) -> int:
    config = load_config(config_path)
    db = get_db(config)
    client = BinanceClient(config)
    skipped_stock = 0
    try:
        raw_tokens = client.fetch_token_list()
        count = 0
        with db.connect() as conn:
            db.ensure_bootstrap_started(conn)
            # A single read replaces several remote round trips per unchanged coin.
            known = {}
            if is_serverless_mode(config):
                known = {row["alpha_id"]: row for row in conn.execute("""
                    SELECT alpha_id, symbol, name, chain_id, contract_address, chain_name,
                           offline, source_type, is_stock, listing_time, alpha_listed_at,
                           is_manual, graduated_spot, tier FROM tokens
                """).fetchall()}
            for raw in raw_tokens:
                if not raw.get("alphaId") or not raw.get("contractAddress"):
                    continue
                cached = known.pop(raw["alphaId"], None)
                if parse_bool_int(raw.get("stockState", False)):
                    skipped_stock += 1
                    if is_serverless_mode(config) and (not cached or (
                            cached["is_stock"] and cached["offline"] and cached["tier"] == 10)):
                        continue
                    conn.execute(
                        """
                        UPDATE tokens SET is_stock = 1, offline = 1, tier = 10, updated_at = ?
                        WHERE alpha_id = ?
                        """,
                        (now_iso(), raw["alphaId"]),
                    )
                    continue
                token = normalize_token(raw, config)
                if not token:
                    continue
                if _unchanged(cached, token):
                    count += 1
                    continue
                prior = conn.execute(
                    "SELECT id, offline, symbol, is_manual FROM tokens WHERE alpha_id = ?",
                    (token["alpha_id"],),
                ).fetchone()
                was_offline = int(prior["offline"]) if prior else 0
                is_manual = int(prior["is_manual"]) if prior else 0
                token_id = db.upsert_token(conn, token)
                handle_alpha_offline_transition(
                    db,
                    conn,
                    token_id=token_id,
                    symbol=token["symbol"],
                    alpha_id=token["alpha_id"],
                    was_offline=was_offline,
                    new_offline=int(token.get("offline", 0)),
                    is_manual=is_manual,
                )
                if (
                    was_offline == 0
                    and int(token.get("offline", 0)) == 1
                    and not is_manual
                ):
                    row = conn.execute(
                        "SELECT * FROM tokens WHERE id = ?", (token_id,)
                    ).fetchone()
                    if row:
                        handle_token_offline_graduation(
                            db, conn, client, row, config
                        )
                count += 1
            ensure_alpha_offline_baseline(conn)
            auto_assign_tiers(conn, db, config)
            if not is_serverless_mode(config):
                db.backfill_listing_dates_from_snapshots(conn)
        print(f"Synced {count} tokens, skipped {skipped_stock} stock tokens.")
        return count
    except Exception as exc:
        print(f"Warning: token list sync skipped: {exc}", file=sys.stderr)
        return 0
    finally:
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Binance Alpha token list")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    sync_token_list(args.config)


if __name__ == "__main__":
    main()

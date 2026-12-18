from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.client import BinanceClient
from collector.spot_universe import (
    is_spot_pool_skip_symbol,
    is_usd_quoted_pair,
    spot_base_from_pair,
    spot_pair_matches_symbol,
)
from db.models import get_db, load_config
from db.timezone import now_iso


def anomaly_reason(
    symbol: str,
    spot_pair: str,
    *,
    trading_pairs: set[str] | None = None,
    pair_assets: dict[str, dict[str, str]] | None = None,
) -> str | None:
    sym = (symbol or "").upper()
    pair = (spot_pair or "").upper()
    if not sym or is_spot_pool_skip_symbol(sym):
        return "stablecoin_or_fiat_base"
    if not pair:
        return "missing_spot_pair"
    if not is_usd_quoted_pair(pair, pair_assets):
        return "non_usd_quote"
    if not spot_pair_matches_symbol(sym, pair, pair_assets):
        return "base_symbol_mismatch"
    if trading_pairs is not None and pair not in trading_pairs:
        return "spot_pair_not_trading"
    return None


def load_spot_pair_context(config: dict[str, Any]) -> tuple[set[str], dict[str, dict[str, str]]]:
    client = BinanceClient(config)
    try:
        pair_assets = client.load_spot_pair_assets()
        trading_pairs = set(pair_assets.keys()) or client.load_spot_trading_pairs()
        return trading_pairs, pair_assets
    finally:
        client.close()


def collect_anomalies(config_path: Path | None = None) -> dict[str, Any]:
    config = load_config(config_path)
    trading_pairs, pair_assets = load_spot_pair_context(config)
    db = get_db(config)
    out: dict[str, Any] = {
        "tokens": [],
        "candidates": [],
        "trading_pairs_loaded": len(trading_pairs),
    }
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT id, symbol, spot_pair, tier
            FROM tokens
            WHERE source_type = 'spot_universe'
              AND COALESCE(is_spot_only, 0) = 1
              AND COALESCE(offline, 0) = 0
            ORDER BY symbol, id
            """
        ).fetchall()
        for row in rows:
            reason = anomaly_reason(
                row["symbol"],
                row["spot_pair"],
                trading_pairs=trading_pairs,
                pair_assets=pair_assets,
            )
            if reason:
                out["tokens"].append(
                    {
                        "id": int(row["id"]),
                        "symbol": row["symbol"],
                        "spot_pair": row["spot_pair"],
                        "base": spot_base_from_pair(row["spot_pair"] or "", pair_assets),
                        "tier": row["tier"],
                        "reason": reason,
                    }
                )

        candidate_rows = conn.execute(
            """
            SELECT id, token_id, symbol, spot_pair, status, skip_reason
            FROM spot_universe_candidates
            WHERE COALESCE(status, '') != 'skipped'
            ORDER BY symbol, id
            """
        ).fetchall()
        for row in candidate_rows:
            reason = anomaly_reason(
                row["symbol"],
                row["spot_pair"],
                trading_pairs=trading_pairs,
                pair_assets=pair_assets,
            )
            if reason:
                out["candidates"].append(
                    {
                        "id": int(row["id"]),
                        "token_id": row["token_id"],
                        "symbol": row["symbol"],
                        "spot_pair": row["spot_pair"],
                        "status": row["status"],
                        "reason": reason,
                    }
                )
    return out


def apply_cleanup(report: dict[str, Any], config_path: Path | None = None) -> dict[str, int]:
    config = load_config(config_path)
    db = get_db(config)
    now = now_iso()
    token_ids = [int(item["id"]) for item in report["tokens"]]
    candidate_ids = [int(item["id"]) for item in report["candidates"]]
    with db.connect() as conn:
        for item in report["tokens"]:
            token_id = int(item["id"])
            db.set_token_tier(conn, token_id, 10, locked=False)
            conn.execute(
                """
                UPDATE spot_universe_candidates
                SET status = 'skipped',
                    skip_reason = ?,
                    last_checked_at = ?
                WHERE token_id = ?
                """,
                (item["reason"], now, token_id),
            )
        for item in report["candidates"]:
            conn.execute(
                """
                UPDATE spot_universe_candidates
                SET status = 'skipped',
                    skip_reason = ?,
                    last_checked_at = ?
                WHERE id = ?
                """,
                (item["reason"], now, int(item["id"])),
            )
    return {
        "tokens_archived": len(set(token_ids)),
        "candidates_skipped": len(set(candidate_ids)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Dry-run/apply cleanup for bad spot universe pairs")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--apply", action="store_true", help="Write tier/skipped updates")
    args = parser.parse_args()

    report = collect_anomalies(args.config)
    result: dict[str, Any] = {
        "mode": "apply" if args.apply else "dry-run",
        "summary": {
            "tokens": len(report["tokens"]),
            "candidates": len(report["candidates"]),
            "trading_pairs_loaded": report["trading_pairs_loaded"],
        },
        "anomalies": report,
    }
    if args.apply:
        result["applied"] = apply_cleanup(report, args.config)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

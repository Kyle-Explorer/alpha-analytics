from __future__ import annotations

import json
import re
import sqlite3
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

from db.timezone import now_iso

ROOT = Path(__file__).resolve().parent.parent
OVERRIDES_PATH = ROOT / "data" / "token_lifecycle_overrides.yaml"

# Rebrand keywords that are safe even when pause/hack words appear nearby.
REBRAND_SAFE_KEYWORDS = ("rebrand", "rename", "改名")
# These can appear in hack/pause announcements (contract migration, emergency swap).
REBRAND_AMBIGUOUS_KEYWORDS = ("migration", "migrate", "swap", "1:1", "迁移")
LISTING_KEYWORDS = ("will list", "lists", "listing", "上线", "上现货")
FUTURES_KEYWORDS = ("futures", "perpetual", "contract", "合约")
# Tight delist: bare "remove" alone is too noisy (pause / temporary remove).
DELIST_KEYWORDS = ("delist", "下架", "removal")
DELIST_WILL_REMOVE = ("will remove", "removing")
PAUSE_KEYWORDS = (
    "pause",
    "suspend",
    "halt",
    "hack",
    "exploit",
    "暂停",
    "攻击",
    "暂停交易",
)


def load_manual_overrides() -> list[dict[str, Any]]:
    if not OVERRIDES_PATH.exists():
        return []
    with open(OVERRIDES_PATH, encoding="utf-8") as f:
        data = yaml.safe_load(f) or []
    return data if isinstance(data, list) else []


def _latest_snapshot(conn: sqlite3.Connection, token_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT s.*, t.spot_listed_at, t.futures_listed_at
        FROM snapshots s
        JOIN tokens t ON t.id = s.token_id
        WHERE s.token_id = ?
        ORDER BY s.captured_at DESC
        LIMIT 1
        """,
        (token_id,),
    ).fetchone()
    return dict(row) if row else None


def _find_token_by_symbol(conn: sqlite3.Connection, symbol: str) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT * FROM tokens
        WHERE UPPER(symbol) = ? AND is_stock = 0
        ORDER BY offline ASC, id DESC
        LIMIT 1
        """,
        (symbol.strip().upper(),),
    ).fetchone()


def _name_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a.upper(), b.upper()).ratio()


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def _near_neighbor_same_length(a: str, b: str) -> bool:
    """True for equal-length tickers differing by one char (NES vs NEA)."""
    if not a or not b or len(a) != len(b) or a == b:
        return False
    return _edit_distance(a, b) == 1


def _trivial_symbol_suffix(short: str, long: str) -> bool:
    """True when long is short plus a common plural/version suffix only."""
    if not long.startswith(short) or len(long) <= len(short):
        return False
    extra = long[len(short) :]
    return extra in {"S", "ES", "TS", "COIN", "TOKEN", "2", "V2"}


def _symbols_likely_migration(a: str, b: str) -> bool:
    """True when one ticker plausibly replaced the other (e.g. FOGO -> FOGOX).

    Requires short side length >= 3 to avoid false matches like HOME → ME.
    Rejects trivial suffix-only pairs like BEE → BEETS or CAT → CATS.
    Rejects equal-length near-neighbors like NES → NEA.
    """
    if not a or not b or a == b:
        return False
    if _near_neighbor_same_length(a, b):
        return False
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) < 3:
        return False
    if short not in (long[: len(short)], long[-len(short) :]):
        return False
    if _trivial_symbol_suffix(short, long):
        return False
    return True


def _same_contract(token: sqlite3.Row, other: sqlite3.Row) -> bool:
    left = (token["contract_address"] or "").strip().lower()
    right = (other["contract_address"] or "").strip().lower()
    return bool(left and right and left == right)


def _tokens_likely_migration(token: sqlite3.Row, other: sqlite3.Row) -> bool:
    """Migration only with ticker pattern plus name or contract corroboration.

    Name similarity alone is never enough (blocks NES Protocol ↔ NEA Protocol).
    """
    sym_a = (token["symbol"] or "").upper()
    sym_b = (other["symbol"] or "").upper()
    if not _symbols_likely_migration(sym_a, sym_b):
        return False
    name_match = _name_similarity(token["name"] or "", other["name"] or "") >= 0.72
    return name_match or _same_contract(token, other)


def is_contract_replacement_pair(
    old_token: sqlite3.Row,
    new_token: sqlite3.Row,
) -> bool:
    """Strict 1:1 token swap by contract address on the same chain.

    Requires both symbols and normalized names to match exactly, distinct alpha ids
    and distinct contracts, old offline and new online, and the new token listed later.
    Does not rely on fuzzy symbol patterns (avoids NES/NEA-style confusion).
    """
    sym_old = (old_token["symbol"] or "").upper()
    sym_new = (new_token["symbol"] or "").upper()
    name_old = (old_token["name"] or "").strip()
    name_new = (new_token["name"] or "").strip()
    if not sym_old or sym_old != sym_new:
        return False
    # Name must be exact (case-insensitive) after normalization to avoid
    # "NES Protocol" vs "Nesa" style drift.
    if name_old.upper() != name_new.upper():
        return False

    chain_old = str(old_token["chain_id"] or "")
    chain_new = str(new_token["chain_id"] or "")
    if not chain_old or chain_old != chain_new:
        return False

    alpha_old = (old_token["alpha_id"] or "").strip().upper()
    alpha_new = (new_token["alpha_id"] or "").strip().upper()
    if not alpha_old or alpha_old == alpha_new:
        return False

    contract_old = (old_token["contract_address"] or "").strip().lower()
    contract_new = (new_token["contract_address"] or "").strip().lower()
    if not contract_old or contract_old == contract_new:
        return False

    # Old must be offline, new must be active.
    if int(old_token["offline"] or 0) != 1:
        return False
    if int(new_token["offline"] or 0) != 0:
        return False

    # New token must have a later listing time when both are known.
    listing_old = old_token["listing_time"] or old_token["alpha_listed_at"]
    listing_new = new_token["listing_time"] or new_token["alpha_listed_at"]
    if listing_old and listing_new:
        if str(listing_new) <= str(listing_old):
            return False

    return True


def resolve_contract_replacement(
    conn: sqlite3.Connection,
    token_row: sqlite3.Row,
) -> dict[str, Any] | None:
    """Find the unique active replacement for an offline same-symbol token.

    Only returns a candidate when exactly one active token matches.
    Multiple candidates mean ambiguity and no auto-association.
    """
    sym = (token_row["symbol"] or "").upper()
    chain_id = str(token_row["chain_id"] or "")
    if not sym or not chain_id:
        return None
    name = (token_row["name"] or "").strip()

    rows = conn.execute(
        """
        SELECT * FROM tokens
        WHERE UPPER(symbol) = ? AND chain_id = ?
          AND COALESCE(offline, 0) = 0 AND is_stock = 0
        """,
        (sym, chain_id),
    ).fetchall()

    # For exact-name matching: prefer tokens whose normalized name matches.
    if name:
        matches = [r for r in rows if (r["name"] or "").strip().upper() == name.upper()]
        if len(matches) == 1:
            candidate = matches[0]
            if is_contract_replacement_pair(token_row, candidate):
                return {
                    "token_id": int(token_row["id"]),
                    "related_token_id": int(candidate["id"]),
                    "reason_type": "contract_replacement",
                    "reason_label": f"{sym} 换合约迁移至新 Alpha 条目 #{candidate['id']}",
                    "confidence": "high",
                    "evidence_source": "alpha_contract_swap",
                    "evidence_url": None,
                    "evidence_title": "同名同链新合约自动识别",
                    "details": {
                        "old_alpha_id": token_row["alpha_id"],
                        "new_alpha_id": candidate["alpha_id"],
                        "old_contract": token_row["contract_address"],
                        "new_contract": candidate["contract_address"],
                        "chain_id": chain_id,
                    },
                }
    # Without name, require strict symbol match and a single active candidate.
    if len(rows) == 1:
        candidate = rows[0]
        if is_contract_replacement_pair(token_row, candidate):
            return {
                "token_id": int(token_row["id"]),
                "related_token_id": int(candidate["id"]),
                "reason_type": "contract_replacement",
                "reason_label": f"{sym} 换合约迁移至新 Alpha 条目 #{candidate['id']}",
                "confidence": "high",
                "evidence_source": "alpha_contract_swap",
                "evidence_url": None,
                "evidence_title": "同名同链新合约自动识别",
                "details": {
                    "old_alpha_id": token_row["alpha_id"],
                    "new_alpha_id": candidate["alpha_id"],
                    "old_contract": token_row["contract_address"],
                    "new_contract": candidate["contract_address"],
                    "chain_id": chain_id,
                },
            }
    return None


def clear_weak_lifecycle_relations(conn: sqlite3.Connection) -> int:
    """Drop auto-inferred relist reasons that fail stronger migration checks."""
    rows = conn.execute(
        """
        SELECT r.token_id, r.reason_type, t.offline,
               t.symbol AS sym, rt.symbol AS related_symbol, rt.id AS related_id
        FROM token_lifecycle_reasons r
        JOIN tokens t ON t.id = r.token_id
        LEFT JOIN tokens rt ON rt.id = r.related_token_id
        WHERE r.reason_type = 'alpha_relisted_as_new_token'
          AND r.resolved_by != 'manual'
        """
    ).fetchall()
    cleared = 0
    for row in rows:
        token = conn.execute("SELECT * FROM tokens WHERE id = ?", (int(row["token_id"]),)).fetchone()
        if not token:
            continue
        related = (
            conn.execute("SELECT * FROM tokens WHERE id = ?", (int(row["related_id"]),)).fetchone()
            if row["related_id"]
            else None
        )
        weak_relation = not related or not _tokens_likely_migration(token, related)
        stale_for_online = int(row["offline"] or 0) == 0
        if weak_relation or stale_for_online:
            conn.execute(
                "DELETE FROM token_lifecycle_reasons WHERE token_id = ?",
                (int(row["token_id"]),),
            )
            cleared += 1
    return cleared


def _related_active_tokens(conn: sqlite3.Connection, token: sqlite3.Row) -> list[sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT * FROM tokens
        WHERE offline = 0 AND is_stock = 0 AND id != ?
        ORDER BY symbol
        """,
        (token["id"],),
    ).fetchall()
    related: list[sqlite3.Row] = []
    for row in rows:
        if _tokens_likely_migration(token, row):
            related.append(row)
    return related


def _announcements_for_token(
    conn: sqlite3.Connection, token: sqlite3.Row
) -> list[dict[str, Any]]:
    sym = (token["symbol"] or "").upper()
    name = (token["name"] or "").upper()
    rows = conn.execute(
        """
        SELECT code, title, release_time, url, catalog_name
        FROM binance_announcement_cache
        ORDER BY release_time DESC
        LIMIT 500
        """
    ).fetchall()
    hits: list[dict[str, Any]] = []
    for row in rows:
        title = (row["title"] or "").upper()
        if sym and re.search(rf"\b{re.escape(sym)}\b", title):
            hits.append(dict(row))
            continue
        if name and len(name) >= 4 and name in title:
            hits.append(dict(row))
    return hits


def _title_has_any(title: str, keywords: tuple[str, ...]) -> bool:
    lower = title.lower()
    return any(k in lower for k in keywords)


def _title_is_delist(title: str) -> bool:
    if _title_has_any(title, DELIST_KEYWORDS):
        return True
    lower = title.lower()
    if any(k in lower for k in DELIST_WILL_REMOVE):
        # Prefer trading-pair context so bare "will remove" noise is reduced.
        if any(x in lower for x in ("trading", "pair", "spot", "futures", "交易对", "交易")):
            return True
    return False


def _title_is_rebrand(title: str) -> bool:
    """Rebrand only when safe keywords hit, or ambiguous ones without pause/hack."""
    if _title_has_any(title, REBRAND_SAFE_KEYWORDS):
        return True
    if _title_has_any(title, REBRAND_AMBIGUOUS_KEYWORDS) and not _title_has_any(
        title, PAUSE_KEYWORDS
    ):
        return True
    return False


def _upsert_reason(conn: sqlite3.Connection, payload: dict[str, Any]) -> None:
    existing = conn.execute(
        "SELECT resolved_by FROM token_lifecycle_reasons WHERE token_id = ?",
        (payload["token_id"],),
    ).fetchone()
    if existing and existing["resolved_by"] == "manual" and payload.get("resolved_by") != "manual":
        return
    conn.execute(
        """
        INSERT INTO token_lifecycle_reasons (
            token_id, reason_type, reason_label, confidence,
            evidence_source, evidence_url, evidence_title,
            related_token_id, details_json, resolved_at, resolved_by
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(token_id) DO UPDATE SET
            reason_type = excluded.reason_type,
            reason_label = excluded.reason_label,
            confidence = excluded.confidence,
            evidence_source = excluded.evidence_source,
            evidence_url = excluded.evidence_url,
            evidence_title = excluded.evidence_title,
            related_token_id = excluded.related_token_id,
            details_json = excluded.details_json,
            resolved_at = excluded.resolved_at,
            resolved_by = excluded.resolved_by
        """,
        (
            payload["token_id"],
            payload["reason_type"],
            payload["reason_label"],
            payload.get("confidence", "medium"),
            payload.get("evidence_source"),
            payload.get("evidence_url"),
            payload.get("evidence_title"),
            payload.get("related_token_id"),
            json.dumps(payload.get("details") or {}, ensure_ascii=False),
            payload.get("resolved_at") or now_iso(),
            payload.get("resolved_by", "auto"),
        ),
    )


def _find_token_for_override(
    conn: sqlite3.Connection,
    item: dict[str, Any],
) -> sqlite3.Row | None:
    """Resolve an override target to a single token row.

    Prefer alpha_id when present; fall back to symbol.
    """
    alpha_id = str(item.get("alpha_id", "")).strip().upper()
    if alpha_id:
        row = conn.execute(
            "SELECT * FROM tokens WHERE UPPER(alpha_id) = ? AND is_stock = 0",
            (alpha_id,),
        ).fetchone()
        if row:
            return row
    return _find_token_by_symbol(conn, item.get("symbol", ""))


def _find_related_for_override(
    conn: sqlite3.Connection,
    item: dict[str, Any],
) -> sqlite3.Row | None:
    related_alpha_id = str(item.get("related_alpha_id", "")).strip().upper()
    if related_alpha_id:
        row = conn.execute(
            "SELECT * FROM tokens WHERE UPPER(alpha_id) = ? AND is_stock = 0",
            (related_alpha_id,),
        ).fetchone()
        if row:
            return row
    related_symbol = item.get("related_symbol")
    if related_symbol:
        return _find_token_by_symbol(conn, related_symbol)
    return None


def apply_manual_overrides(conn: sqlite3.Connection) -> int:
    count = 0
    for item in load_manual_overrides():
        token = _find_token_for_override(conn, item)
        if not token:
            continue
        related_id = None
        related = _find_related_for_override(conn, item)
        if related:
            related_id = int(related["id"])
        _upsert_reason(
            conn,
            {
                "token_id": int(token["id"]),
                "reason_type": item.get("reason_type", "manual_verified"),
                "reason_label": item.get("reason_label") or "人工确认",
                "confidence": item.get("confidence", "verified"),
                "evidence_source": item.get("evidence_source", "manual_override"),
                "evidence_url": item.get("evidence_url"),
                "evidence_title": item.get("evidence_title"),
                "related_token_id": related_id,
                "resolved_by": "manual",
                "details": {
                    "related_symbol": item.get("related_symbol"),
                    "related_alpha_id": item.get("related_alpha_id"),
                    "alpha_id": item.get("alpha_id"),
                },
            },
        )
        if item.get("reason_type") == "contract_replacement" and related_id:
            _apply_contract_replacement_side_effects(
                conn, int(token["id"]), related_id
            )
        count += 1
    return count


def infer_reason_for_token(conn: sqlite3.Connection, token: sqlite3.Row) -> dict[str, Any] | None:
    token_id = int(token["id"])
    existing = conn.execute(
        "SELECT resolved_by FROM token_lifecycle_reasons WHERE token_id = ?",
        (token_id,),
    ).fetchone()
    if existing and existing["resolved_by"] == "manual":
        return None

    snap = _latest_snapshot(conn, token_id)
    announcements = _announcements_for_token(conn, token)
    related = _related_active_tokens(conn, token)
    symbol = token["symbol"] or ""

    for ann in announcements:
        title = ann.get("title") or ""
        # Pause / hack first: never treat as delist or rebrand via ambiguous words.
        if _title_has_any(title, PAUSE_KEYWORDS):
            return {
                "token_id": token_id,
                "reason_type": "trading_paused",
                "reason_label": f"{symbol} 交易暂停（待恢复）",
                "confidence": "high",
                "evidence_source": "binance_announcement",
                "evidence_url": ann.get("url"),
                "evidence_title": ann.get("title"),
                "related_token_id": None,
                "details": {"announcement_code": ann.get("code")},
            }
        if _title_is_rebrand(title):
            rel = related[0] if related else None
            return {
                "token_id": token_id,
                "reason_type": "rebrand_migration",
                "reason_label": f"{symbol} 品牌/代币迁移（公告证据）",
                "confidence": "high",
                "evidence_source": "binance_announcement",
                "evidence_url": ann.get("url"),
                "evidence_title": ann.get("title"),
                "related_token_id": int(rel["id"]) if rel else None,
                "details": {"announcement_code": ann.get("code")},
            }
        if _title_has_any(title, FUTURES_KEYWORDS):
            return {
                "token_id": token_id,
                "reason_type": "graduated_futures",
                "reason_label": f"{symbol} 合约上线（公告证据）",
                "confidence": "high",
                "evidence_source": "binance_announcement",
                "evidence_url": ann.get("url"),
                "evidence_title": ann.get("title"),
                "details": {},
            }
        if _title_has_any(title, LISTING_KEYWORDS):
            return {
                "token_id": token_id,
                "reason_type": "graduated_spot",
                "reason_label": f"{symbol} 现货上线（公告证据）",
                "confidence": "high",
                "evidence_source": "binance_announcement",
                "evidence_url": ann.get("url"),
                "evidence_title": ann.get("title"),
                "details": {},
            }
        if _title_is_delist(title):
            return {
                "token_id": token_id,
                "reason_type": "alpha_removed_trading_active",
                "reason_label": f"{symbol} Alpha 条目离开（公告提及 delist）",
                "confidence": "medium",
                "evidence_source": "binance_announcement",
                "evidence_url": ann.get("url"),
                "evidence_title": ann.get("title"),
                "details": {},
            }

    contract_replacement = resolve_contract_replacement(conn, token)
    if contract_replacement:
        return contract_replacement

    if related:
        rel = related[0]
        if _tokens_likely_migration(token, rel):
            return {
                "token_id": token_id,
                "reason_type": "alpha_relisted_as_new_token",
                "reason_label": f"{symbol} 旧 Alpha 条目离开，相关活跃条目 {rel['symbol']}",
                "confidence": "medium",
                "evidence_source": "token_relation",
                "related_token_id": int(rel["id"]),
                "details": {"related_symbol": rel["symbol"]},
            }

    has_futures = bool(snap and int(snap.get("has_futures") or 0) == 1)
    has_spot = bool(
        snap
        and (
            int(snap.get("listing_cex") or 0) == 1
            or snap.get("spot_listed_at")
            or token["spot_listed_at"]
        )
    )
    if has_futures and not has_spot:
        return {
            "token_id": token_id,
            "reason_type": "graduated_futures",
            "reason_label": f"{symbol} Alpha 条目离开，检测到合约交易数据",
            "confidence": "medium",
            "evidence_source": "snapshot",
            "details": {"has_futures": True},
        }
    if has_futures or has_spot:
        return {
            "token_id": token_id,
            "reason_type": "alpha_removed_trading_active",
            "reason_label": f"{symbol} Alpha 条目离开，但仍有现货/合约交易证据",
            "confidence": "medium",
            "evidence_source": "snapshot",
            "details": {"has_futures": has_futures, "has_spot": has_spot},
        }

    return {
        "token_id": token_id,
        "reason_type": "alpha_removed_unverified",
        "reason_label": f"{symbol} Alpha API offline，原因待核实",
        "confidence": "low",
        "evidence_source": "alpha_api",
        "details": {},
    }


def _archive_replaced_old_token(
    conn: sqlite3.Connection,
    old_token_id: int,
    new_token_id: int,
) -> None:
    """Stop collecting the deprecated contract and preserve history.

    Snapshots, events and scores remain on the old token_id.
    Watchlist row is removed from the old token if the new token already owns it.
    """
    from db.repositories.tokens import set_token_tier

    set_token_tier(conn, old_token_id, 10, locked=False)
    conn.execute(
        """
        UPDATE tokens SET offline = 1, updated_at = ? WHERE id = ?
        """,
        (now_iso(), old_token_id),
    )
    # Move any remaining watchlist row to the new token; if new already exists,
    # just drop the old one to satisfy the UNIQUE constraint.
    conn.execute(
        """
        DELETE FROM watchlist WHERE token_id = ?
          AND EXISTS (SELECT 1 FROM watchlist WHERE token_id = ?)
        """,
        (old_token_id, new_token_id),
    )
    conn.execute(
        """
        UPDATE watchlist SET token_id = ? WHERE token_id = ?
        """,
        (new_token_id, old_token_id),
    )


def _inherit_tracking_state(
    conn: sqlite3.Connection,
    old_token_id: int,
    new_token_id: int,
) -> None:
    """Promote the new token to the best tracking state from the old token.

    If the old token was in watchlist or tier 0, transfer it.
    Does not downgrade if the new token is already tracked.
    """
    old = conn.execute(
        "SELECT tier, tier_locked, collect_interval_minutes FROM tokens WHERE id = ?",
        (old_token_id,),
    ).fetchone()
    if not old:
        return

    old_tier = int(old["tier"] if old["tier"] is not None else 1)
    new = conn.execute(
        "SELECT tier, tier_locked FROM tokens WHERE id = ?",
        (new_token_id,),
    ).fetchone()
    new_tier = int(new["tier"] if new["tier"] is not None else 1)

    # Inherit tier 0 (high-frequency manual tracking) only.
    if old_tier == 0 and new_tier != 0:
        from db.repositories.tokens import set_token_tier

        collect_interval = old["collect_interval_minutes"]
        set_token_tier(
            conn,
            new_token_id,
            0,
            locked=True,
            collect_interval_minutes=int(collect_interval) if collect_interval else None,
        )

    in_watchlist = conn.execute(
        "SELECT 1 FROM watchlist WHERE token_id = ?",
        (new_token_id,),
    ).fetchone()
    if not in_watchlist:
        conn.execute(
            "INSERT OR IGNORE INTO watchlist (token_id) SELECT ? WHERE EXISTS (SELECT 1 FROM watchlist WHERE token_id = ?)",
            (new_token_id, old_token_id),
        )


def _apply_contract_replacement_side_effects(
    conn: sqlite3.Connection,
    old_token_id: int,
    new_token_id: int,
) -> None:
    """Archive the deprecated token and transfer tracking state to the new token."""
    _inherit_tracking_state(conn, old_token_id, new_token_id)
    _archive_replaced_old_token(conn, old_token_id, new_token_id)
    # The new token may carry a stale manual pause reason from an earlier
    # symbol-only override. Remove it so the new contract is tracked normally.
    conn.execute(
        """
        DELETE FROM token_lifecycle_reasons
        WHERE token_id = ?
          AND resolved_by = 'manual'
          AND reason_type = 'trading_paused'
        """,
        (new_token_id,),
    )


def resolve_all_lifecycle_reasons(conn: sqlite3.Connection) -> dict[str, int]:
    apply_manual_overrides(conn)
    stats = {"total": 0, "updated": 0, "manual": 0, "unverified": 0, "cleared": 0}
    stats["cleared"] = clear_weak_lifecycle_relations(conn)
    tokens = conn.execute(
        """
        SELECT * FROM tokens
        WHERE offline = 1 AND is_manual = 0 AND is_stock = 0
        ORDER BY symbol
        """
    ).fetchall()
    stats["total"] = len(tokens)
    for token in tokens:
        manual = conn.execute(
            "SELECT 1 FROM token_lifecycle_reasons WHERE token_id = ? AND resolved_by = 'manual'",
            (token["id"],),
        ).fetchone()
        if manual:
            # A manual contract replacement still needs side effects applied.
            manual_reason = conn.execute(
                "SELECT reason_type, related_token_id FROM token_lifecycle_reasons WHERE token_id = ?",
                (token["id"],),
            ).fetchone()
            if (
                manual_reason
                and manual_reason["reason_type"] == "contract_replacement"
                and manual_reason["related_token_id"]
            ):
                _apply_contract_replacement_side_effects(
                    conn,
                    int(token["id"]),
                    int(manual_reason["related_token_id"]),
                )
            stats["manual"] += 1
            continue
        reason = infer_reason_for_token(conn, token)
        if not reason:
            continue
        _upsert_reason(conn, reason)
        stats["updated"] += 1
        if reason["reason_type"] == "alpha_removed_unverified":
            stats["unverified"] += 1
        if reason.get("reason_type") == "contract_replacement" and reason.get("related_token_id"):
            _apply_contract_replacement_side_effects(
                conn,
                int(token["id"]),
                int(reason["related_token_id"]),
            )
    return stats

from __future__ import annotations

from pathlib import Path

from collector.token_lifecycle_reasoner import (
    _symbols_likely_migration,
    _title_is_delist,
    _title_is_rebrand,
    _tokens_likely_migration,
    infer_reason_for_token,
    is_contract_replacement_pair,
    resolve_all_lifecycle_reasons,
    resolve_contract_replacement,
)
from db.models import Database
from db.timezone import now_datetime


def test_nes_not_linked_to_nea_by_name(tmp_path: Path):
    db = Database(tmp_path / "nes_nea.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier
            ) VALUES
                ('nes', 'NES', 'NES Protocol', '56', '0xnes', 1, 'alpha', 1),
                ('nea', 'NEA', 'NEA Protocol', '56', '0xnea', 0, 'alpha', 3)
            """
        )
        nes = conn.execute("SELECT * FROM tokens WHERE symbol='NES'").fetchone()
        nea = conn.execute("SELECT * FROM tokens WHERE symbol='NEA'").fetchone()
        assert _symbols_likely_migration("NES", "NEA") is False
        assert _tokens_likely_migration(nes, nea) is False

        reason = infer_reason_for_token(conn, nes)
        assert reason is not None
        assert reason["reason_type"] == "alpha_removed_unverified"
        assert reason.get("related_token_id") is None


def test_pause_hack_announcement_is_trading_paused(tmp_path: Path):
    db = Database(tmp_path / "pause.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier
            ) VALUES ('nes', 'NES', 'NES Protocol', '56', '0xnes', 1, 'alpha', 0)
            """
        )
        conn.execute(
            """
            INSERT INTO binance_announcement_cache (
                code, title, release_time, url, catalog_name, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "c1",
                "NES trading paused after hack; project requests temporary halt",
                now_datetime().isoformat(),
                "https://example.com/nes-pause",
                "Latest",
                now_datetime().isoformat(),
            ),
        )
        nes = conn.execute("SELECT * FROM tokens WHERE symbol='NES'").fetchone()
        reason = infer_reason_for_token(conn, nes)
        assert reason is not None
        assert reason["reason_type"] == "trading_paused"
        assert reason.get("related_token_id") is None
        assert "暂停" in reason["reason_label"] or "paused" in reason["reason_label"].lower()


def test_remove_alone_is_not_delist():
    assert _title_is_delist("Please remove temporary listing notice") is False
    assert _title_is_delist("Binance Will Delist NES") is True
    assert _title_is_delist("Binance Will Remove NESUSDT Trading Pair") is True


def test_migration_keyword_with_hack_is_not_rebrand():
    assert _title_is_rebrand("Emergency migration after hack — trading paused") is False
    assert _title_is_rebrand("Project rebrands to NewName") is True
    assert _title_is_rebrand("Token migration to new contract 1:1") is True


def test_fogo_to_fogox_still_migrates(tmp_path: Path):
    db = Database(tmp_path / "fogo.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier
            ) VALUES
                ('a4', 'FOGO', 'Fogo Protocol', '56', '0xdef', 1, 'alpha', 3),
                ('a3', 'FOGOX', 'Fogo Protocol X', '56', '0xabc', 0, 'alpha', 3)
            """
        )
        fogo = conn.execute("SELECT * FROM tokens WHERE symbol='FOGO'").fetchone()
        fogox = conn.execute("SELECT * FROM tokens WHERE symbol='FOGOX'").fetchone()
        assert _tokens_likely_migration(fogo, fogox) is True
        reason = infer_reason_for_token(conn, fogo)
        assert reason is not None
        assert reason["reason_type"] == "alpha_relisted_as_new_token"
        assert int(reason["related_token_id"]) == int(fogox["id"])


def _insert_pair(
    conn,
    *,
    old_alpha: str,
    new_alpha: str,
    symbol: str,
    name: str,
    chain: str,
    old_contract: str,
    new_contract: str,
    old_listing: str,
    new_listing: str,
    new_tier: int = 1,
):
    conn.execute(
        """
        INSERT INTO tokens (
            alpha_id, symbol, name, chain_id, contract_address,
            listing_time, alpha_listed_at, offline, source_type, tier, tier_locked
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'alpha', 0, 1),
               (?, ?, ?, ?, ?, ?, ?, 0, 'alpha', ?, 0)
        """,
        (
            old_alpha, symbol, name, chain, old_contract, old_listing, old_listing,
            new_alpha, symbol, name, chain, new_contract, new_listing, new_listing,
            new_tier,
        ),
    )


def test_contract_replacement_pair_requires_exact_symbol_and_name(tmp_path: Path):
    db = Database(tmp_path / "swap.db")
    db.init_schema()
    with db.connect() as conn:
        _insert_pair(
            conn,
            old_alpha="ALPHA_994",
            new_alpha="ALPHA_1156",
            symbol="NES",
            name="Nesa",
            chain="56",
            old_contract="0xold",
            new_contract="0xnew",
            old_listing="2026-01-01T00:00:00+08:00",
            new_listing="2026-09-09T00:00:00+08:00",
        )
        old = conn.execute("SELECT * FROM tokens WHERE alpha_id='ALPHA_994'").fetchone()
        new = conn.execute("SELECT * FROM tokens WHERE alpha_id='ALPHA_1156'").fetchone()
        assert is_contract_replacement_pair(old, new)

        # Drifted name should not match.
        assert not is_contract_replacement_pair(
            conn.execute("SELECT * FROM tokens WHERE alpha_id='ALPHA_994'").fetchone(),
            {**dict(new), "name": "Nesa New"},
        )


def test_contract_replacement_rejects_same_contract_or_new_offline(tmp_path: Path):
    db = Database(tmp_path / "swap2.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                listing_time, alpha_listed_at, offline, source_type, tier, tier_locked
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'alpha', 0, 1),
                   (?, ?, ?, ?, ?, ?, ?, 1, 'alpha', 1, 0)
            """,
            (
                "A1", "X", "X", "56", "0xA", "2026-01-01T00:00:00+08:00",
                "2026-01-01T00:00:00+08:00",
                "A2", "X", "X", "56", "0xB", "2026-09-09T00:00:00+08:00",
                "2026-09-09T00:00:00+08:00",
            ),
        )
        old = conn.execute("SELECT * FROM tokens WHERE alpha_id='A1'").fetchone()
        new_offline = conn.execute("SELECT * FROM tokens WHERE alpha_id='A2'").fetchone()
        assert not is_contract_replacement_pair(old, new_offline)

        same_contract = {**dict(new_offline), "contract_address": "0xA", "offline": 0}
        assert not is_contract_replacement_pair(old, same_contract)


def test_contract_replacement_ambiguity_is_not_auto_linked(tmp_path: Path):
    db = Database(tmp_path / "ambiguous.db")
    db.init_schema()
    with db.connect() as conn:
        _insert_pair(
            conn,
            old_alpha="A1",
            new_alpha="A2",
            symbol="DUP",
            name="Dup Token",
            chain="56",
            old_contract="0xold",
            new_contract="0xnew1",
            old_listing="2026-01-01T00:00:00+08:00",
            new_listing="2026-09-09T00:00:00+08:00",
        )
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                listing_time, alpha_listed_at, offline, source_type, tier
            ) VALUES ('A3', 'DUP', 'Dup Token', '56', '0xnew2', '2026-09-10T00:00:00+08:00',
                     '2026-09-10T00:00:00+08:00', 0, 'alpha', 1)
            """
        )
        old = conn.execute("SELECT * FROM tokens WHERE alpha_id='A1'").fetchone()
        reason = resolve_contract_replacement(conn, old)
        assert reason is None


def test_resolve_all_lifecycle_reasons_transfers_tracking_state(tmp_path: Path):
    db = Database(tmp_path / "transfer.db")
    db.init_schema()
    with db.connect() as conn:
        # Avoid colliding with real project overrides; use synthetic ids.
        _insert_pair(
            conn,
            old_alpha="TEST_994",
            new_alpha="TEST_1156",
            symbol="MIG",
            name="Mig Token",
            chain="56",
            old_contract="0xold",
            new_contract="0xnew",
            old_listing="2026-01-01T00:00:00+08:00",
            new_listing="2026-09-09T00:00:00+08:00",
            new_tier=1,
        )
        old_id = conn.execute(
            "SELECT id FROM tokens WHERE alpha_id='TEST_994'"
        ).fetchone()["id"]
        new_id = conn.execute(
            "SELECT id FROM tokens WHERE alpha_id='TEST_1156'"
        ).fetchone()["id"]
        conn.execute("INSERT INTO watchlist (token_id) VALUES (?)", (old_id,))
        stats = resolve_all_lifecycle_reasons(conn)

        old_tier = conn.execute(
            "SELECT tier, offline FROM tokens WHERE id = ?", (old_id,)
        ).fetchone()
        assert int(old_tier["tier"]) == 10
        assert int(old_tier["offline"]) == 1

        new_tier = conn.execute(
            "SELECT tier, tier_locked, collect_interval_minutes FROM tokens WHERE id = ?",
            (new_id,),
        ).fetchone()
        assert int(new_tier["tier"]) == 0
        assert int(new_tier["tier_locked"]) == 1

        in_watchlist = conn.execute(
            "SELECT 1 FROM watchlist WHERE token_id = ?", (new_id,)
        ).fetchone()
        assert in_watchlist is not None
        assert stats["updated"] >= 1

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from collector.alpha_spot_graduation import (
    evaluate_graduation,
    graduate_token,
    handle_token_offline_graduation,
)
from collector.token_lifecycle_reasoner import (
    _symbols_likely_migration,
    _tokens_likely_migration,
)
from db.models import Database, load_config
from db.timezone import now_datetime


def test_symbols_likely_migration_rejects_short_prefix():
    assert _symbols_likely_migration("HOME", "ME") is False
    assert _symbols_likely_migration("DATAIP", "IP") is False  # IP len 2
    assert _symbols_likely_migration("FOGOX", "FOGO") is True
    assert _symbols_likely_migration("NES", "NEA") is False


def test_symbols_likely_migration_rejects_trivial_suffix():
    assert _symbols_likely_migration("BEE", "BEETS") is False
    assert _symbols_likely_migration("CAT", "CATS") is False
    assert _symbols_likely_migration("ACE", "ACES") is False


def test_tokens_likely_migration_requires_corroboration(tmp_path: Path):
    db = Database(tmp_path / "migrate_rel.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier
            ) VALUES
                ('a1', 'BEE', 'DAOBase', '56', '0xdb6f1f098b55e36b036603c8e54663a8d907d6e1', 1, 'alpha', 1),
                ('a2', 'BEETS', 'Beets', '146', '0x2d0e0814e62d80056181f5cd932274405966e4f0', 0, 'alpha', 9)
            """
        )
        bee = conn.execute("SELECT * FROM tokens WHERE symbol='BEE'").fetchone()
        beets = conn.execute("SELECT * FROM tokens WHERE symbol='BEETS'").fetchone()
        assert _tokens_likely_migration(bee, beets) is False

        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier
            ) VALUES ('a3', 'FOGOX', 'Fogo Protocol X', '56', '0xabc', 0, 'alpha', 3)
            """
        )
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier
            ) VALUES ('a4', 'FOGO', 'Fogo Protocol', '56', '0xdef', 1, 'alpha', 3)
            """
        )
        fogo = conn.execute("SELECT * FROM tokens WHERE symbol='FOGO'").fetchone()
        fogox = conn.execute("SELECT * FROM tokens WHERE symbol='FOGOX'").fetchone()
        assert _tokens_likely_migration(fogo, fogox) is True


def test_evaluate_graduation_high_within_window(tmp_path: Path):
    db = Database(tmp_path / "grad.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address,
                offline, source_type, tier, spot_pair
            ) VALUES ('a1', 'AAA', '56', '0xaaa', 1, 'alpha', 3, 'AAAUSDT')
            """
        )
        tid = conn.execute("SELECT id FROM tokens").fetchone()[0]
        now = now_datetime()
        onboard = (now - timedelta(hours=2)).isoformat()
        offline = now.isoformat()
        conn.execute(
            """
            INSERT INTO events (token_id, event_type, event_time, title, source)
            VALUES (?, 'alpha_offline_detected', ?, 'offline', 'auto')
            """,
            (tid, offline),
        )
        row = conn.execute("SELECT * FROM tokens WHERE id = ?", (tid,)).fetchone()
        ev = evaluate_graduation(
            conn,
            row,
            trading_pairs={"AAAUSDT"},
            spot_onboard_by_pair={"AAAUSDT": onboard},
            offline_at=offline,
        )
        assert ev["action"] == "graduate"
        assert ev["confidence"] == "high"


def test_evaluate_graduation_review_when_gap_large(tmp_path: Path):
    db = Database(tmp_path / "grad2.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address,
                offline, source_type, tier, spot_pair
            ) VALUES ('a2', 'BBB', '56', '0xbbb', 1, 'alpha', 3, 'BBBUSDT')
            """
        )
        tid = conn.execute("SELECT id FROM tokens").fetchone()[0]
        now = now_datetime()
        onboard = (now - timedelta(days=30)).isoformat()
        offline = now.isoformat()
        row = conn.execute("SELECT * FROM tokens WHERE id = ?", (tid,)).fetchone()
        ev = evaluate_graduation(
            conn,
            row,
            trading_pairs={"BBBUSDT"},
            spot_onboard_by_pair={"BBBUSDT": onboard},
            offline_at=offline,
        )
        assert ev["action"] == "review"
        assert ev["confidence"] == "medium"


def test_graduate_token_same_row_and_collectible(tmp_path: Path):
    db = Database(tmp_path / "grad3.db")
    db.init_schema()
    config = load_config()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address,
                offline, source_type, tier, spot_pair, market_cap_rank
            ) VALUES ('a3', 'CCC', '56', '0xccc', 1, 'alpha', 3, 'CCCUSDT', 50)
            """
        )
        tid = int(conn.execute("SELECT id FROM tokens").fetchone()[0])
        result = graduate_token(
            db,
            conn,
            tid,
            spot_pair="CCCUSDT",
            config=config,
            market_cap_rank=50,
            source_kind="market_cap_top200",
            resolved_by="auto",
        )
        assert result["ok"] is True
        row = conn.execute("SELECT * FROM tokens WHERE id = ?", (tid,)).fetchone()
        assert int(row["graduated_spot"]) == 1
        assert int(row["offline"]) == 0
        assert int(row["is_spot_only"]) == 0  # Alpha-style collection/UI
        assert int(row["tier"]) < 10
        collectible = {int(r["id"]) for r in db.get_collectible_tokens(conn)}
        assert tid in collectible


def test_graduate_keeps_alpha_tier_outside_top200(tmp_path: Path):
    db = Database(tmp_path / "grad4.db")
    db.init_schema()
    config = load_config()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address,
                offline, source_type, tier, spot_pair, market_cap_rank,
                alpha_listed_at
            ) VALUES ('a4', 'DDD', '56', '0xddd', 1, 'alpha', 3, 'DDDUSDT', 900, ?)
            """,
            (now_datetime().isoformat(),),
        )
        tid = int(conn.execute("SELECT id FROM tokens").fetchone()[0])
        graduate_token(
            db,
            conn,
            tid,
            spot_pair="DDDUSDT",
            config=config,
            market_cap_rank=900,
            resolved_by="auto",
        )
        row = conn.execute("SELECT * FROM tokens WHERE id = ?", (tid,)).fetchone()
        assert int(row["graduated_spot"]) == 1
        assert int(row["tier"]) == 3  # keep original Alpha tier; do not archive
        collectible = {int(r["id"]) for r in db.get_collectible_tokens(conn)}
        assert tid in collectible


def test_graduate_keeps_tier_when_alpha_listed_long_ago(tmp_path: Path):
    """Graduation recency uses spot_listed_at, not years-old alpha_listed_at."""
    db = Database(tmp_path / "grad_old_alpha.db")
    db.init_schema()
    config = load_config()
    old_alpha = (now_datetime() - timedelta(days=500)).isoformat()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address,
                offline, source_type, tier, spot_pair, alpha_listed_at
            ) VALUES ('a5', 'MUB', '56', '0xmub', 1, 'alpha', 2, 'MUBUSDT', ?)
            """,
            (old_alpha,),
        )
        tid = int(conn.execute("SELECT id FROM tokens").fetchone()[0])
        graduate_token(
            db,
            conn,
            tid,
            spot_pair="MUBUSDT",
            config=config,
            resolved_by="auto",
        )
        row = conn.execute("SELECT tier, spot_listed_at FROM tokens WHERE id = ?", (tid,)).fetchone()
        assert int(row["tier"]) == 2
        assert row["spot_listed_at"]


def test_restore_recent_graduated_default_tier1(tmp_path: Path):
    from collector.alpha_spot_graduation import restore_recent_graduated_collectibles

    db = Database(tmp_path / "grad_restore.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address,
                offline, source_type, tier, spot_pair, graduated_spot,
                is_spot_only, spot_listed_at
            ) VALUES
            ('f1', 'FOGO', '56', '0xf', 0, 'alpha', 10, 'FOGOUSDC', 1, 1, ?),
            ('h1', 'HOME', '56', '0xh', 0, 'alpha', 10, 'HOMEUSDC', 1, 1, ?)
            """,
            (
                now_datetime().isoformat(),
                (now_datetime() - timedelta(days=400)).isoformat(),
            ),
        )
        restored = restore_recent_graduated_collectibles(db, conn, default_tier=1)
        assert len(restored) == 1
        assert restored[0]["symbol"] == "FOGO"
        fogo = conn.execute(
            "SELECT tier, tier_locked FROM tokens WHERE symbol='FOGO'"
        ).fetchone()
        home = conn.execute("SELECT tier FROM tokens WHERE symbol='HOME'").fetchone()
        assert int(fogo["tier"]) == 1
        assert int(fogo["tier_locked"] or 0) == 1
        assert int(home["tier"]) == 10


def test_duplicate_spot_pair_goes_to_review(tmp_path: Path):
    from collector.alpha_spot_graduation import (
        REVIEW_DUPLICATE_SYMBOL,
        find_conflicting_live_token,
        handle_token_offline_graduation,
    )

    db = Database(tmp_path / "grad5.db")
    db.init_schema()
    config = load_config()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, chain_id, contract_address,
                offline, source_type, tier, spot_pair
            ) VALUES
            ('live', 'KAT', '56', '0xlive', 0, 'alpha', 0, 'KATUSDT'),
            ('zombie', 'KAT', '56', '0xzombie', 1, 'alpha', 3, 'KATUSDT')
            """
        )
        live_id = int(
            conn.execute("SELECT id FROM tokens WHERE alpha_id='live'").fetchone()[0]
        )
        zombie_id = int(
            conn.execute("SELECT id FROM tokens WHERE alpha_id='zombie'").fetchone()[0]
        )
        conn.execute(
            "INSERT INTO snapshots (token_id, captured_at, price) VALUES (?, ?, 1.0)",
            (live_id, now_datetime().isoformat()),
        )
        zombie = conn.execute("SELECT * FROM tokens WHERE id=?", (zombie_id,)).fetchone()
        conflict = find_conflicting_live_token(
            conn, zombie_id, spot_pair="KATUSDT", symbol="KAT"
        )
        assert conflict is not None
        assert int(conflict["id"]) == live_id

        class _Client:
            def load_spot_trading_pairs(self):
                return {"KATUSDT"}

        result = handle_token_offline_graduation(
            db,
            conn,
            _Client(),
            zombie,
            config,
            trading_pairs={"KATUSDT"},
            spot_onboard_by_pair={"KATUSDT": now_datetime().isoformat()},
        )
        assert result == "review"
        reason = conn.execute(
            "SELECT reason_type, related_token_id, resolved_by FROM token_lifecycle_reasons WHERE token_id=?",
            (zombie_id,),
        ).fetchone()
        assert reason["reason_type"] == REVIEW_DUPLICATE_SYMBOL
        assert int(reason["related_token_id"]) == live_id
        assert reason["resolved_by"] == "pending"
        row = conn.execute("SELECT graduated_spot FROM tokens WHERE id=?", (zombie_id,)).fetchone()
        assert int(row["graduated_spot"] or 0) == 0


def test_no_spot_pair_with_snapshots_not_auto_delist_review(tmp_path: Path):
    """Offline Alpha with history but no spot pair must not become review_possible_delist."""
    from collector.alpha_spot_graduation import handle_token_offline_graduation

    db = Database(tmp_path / "grad_pause.db")
    db.init_schema()
    config = load_config()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier
            ) VALUES ('nes', 'NES', 'NES Protocol', '56', '0xnes', 1, 'alpha', 1)
            """
        )
        tid = int(conn.execute("SELECT id FROM tokens").fetchone()[0])
        conn.execute(
            "INSERT INTO snapshots (token_id, captured_at, price) VALUES (?, ?, 1.0)",
            (tid, now_datetime().isoformat()),
        )
        row = conn.execute("SELECT * FROM tokens WHERE id=?", (tid,)).fetchone()

        class _Client:
            def load_spot_trading_pairs(self):
                return set()

        result = handle_token_offline_graduation(
            db,
            conn,
            _Client(),
            row,
            config,
            trading_pairs=set(),
            spot_onboard_by_pair={},
        )
        assert result is None
        reason = conn.execute(
            "SELECT reason_type FROM token_lifecycle_reasons WHERE token_id=?",
            (tid,),
        ).fetchone()
        assert reason is None

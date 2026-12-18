from __future__ import annotations

from pathlib import Path

from dashboard.token_picker import load_selected_token_id
from db.models import Database


def test_load_selected_token_id_follows_contract_replacement(tmp_path: Path):
    db = Database(tmp_path / "picker.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier, tier_locked
            ) VALUES
                ('ALPHA_994', 'NES', 'Nesa', '56', '0xold', 1, 'alpha', 10, 0),
                ('ALPHA_1156', 'NES', 'Nesa', '56', '0xnew', 0, 'alpha', 0, 1)
            """
        )
        old_id = conn.execute(
            "SELECT id FROM tokens WHERE alpha_id='ALPHA_994'"
        ).fetchone()["id"]
        new_id = conn.execute(
            "SELECT id FROM tokens WHERE alpha_id='ALPHA_1156'"
        ).fetchone()["id"]
        conn.execute(
            """
            INSERT INTO token_lifecycle_reasons
            (token_id, reason_type, reason_label, confidence,
             evidence_source, related_token_id, details_json, resolved_at, resolved_by)
            VALUES (?, 'contract_replacement', 'NES migrated', 'verified',
                    'manual_override', ?, '{}', '2026-09-11T00:00:00+08:00', 'manual')
            """,
            (old_id, new_id),
        )
        db.set_meta(conn, "dashboard_selected_token_id", str(old_id))

    selected = load_selected_token_id(db)
    assert selected == new_id


def test_load_selected_token_id_stays_on_active_preferred(tmp_path: Path):
    db = Database(tmp_path / "picker2.db")
    db.init_schema()
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                offline, source_type, tier, tier_locked
            ) VALUES
                ('ALPHA_1156', 'NES', 'Nesa', '56', '0xnew', 0, 'alpha', 0, 1)
            """
        )
        new_id = conn.execute(
            "SELECT id FROM tokens WHERE alpha_id='ALPHA_1156'"
        ).fetchone()["id"]
        db.set_meta(conn, "dashboard_selected_token_id", str(new_id))

    selected = load_selected_token_id(db)
    assert selected == new_id

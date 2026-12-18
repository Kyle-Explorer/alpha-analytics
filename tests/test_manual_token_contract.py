from __future__ import annotations

from pathlib import Path

from db.models import Database


def test_get_token_by_contract_finds_existing_row_on_paste(tmp_path: Path):
    db = Database(tmp_path / "manual.db")
    db.init_schema()
    contract = "0x097A5d2c1BeA0B2eb5bF8cB8DdA7fA5F5b81a1c0"
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO tokens (
                alpha_id, symbol, name, chain_id, contract_address,
                tier, offline, is_stock, is_manual, source_type
            ) VALUES (
                'a_nes', 'NES', 'NES', '56', ?,
                0, 0, 0, 0, 'alpha'
            )
            """,
            (contract.lower(),),
        )
        found = db.get_token_by_contract(conn, "56", contract)
        missing = db.get_token_by_contract(conn, "56", "0x" + "ab" * 20)
    assert found is not None
    assert found["symbol"] == "NES"
    assert int(found["is_manual"] or 0) == 0
    assert missing is None

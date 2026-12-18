from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from db.models import Database
from db.repositories import tokens as token_repo


@pytest.fixture
def temp_conn(tmp_path: Path) -> sqlite3.Connection:
    db = Database(tmp_path / "repo.db")
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE tokens (
                id INTEGER PRIMARY KEY,
                symbol TEXT NOT NULL,
                is_stock INTEGER DEFAULT 0,
                offline INTEGER DEFAULT 0,
                is_manual INTEGER DEFAULT 0,
                graduated_spot INTEGER DEFAULT 0,
                tier INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE snapshots (id INTEGER PRIMARY KEY, token_id INTEGER, captured_at TEXT);
            INSERT INTO tokens (symbol, offline, is_manual) VALUES
              ('ACTIVE', 0, 0),
              ('MANUAL', 1, 1),
              ('LEFT', 1, 0);
            """
        )
        conn.commit()
    conn = sqlite3.connect(tmp_path / "repo.db")
    conn.row_factory = sqlite3.Row
    return conn


def test_token_repo_counts(temp_conn: sqlite3.Connection):
    counts = token_repo.get_token_counts(temp_conn)
    assert counts["non_stock"] == 3
    assert counts["active"] == 2
    assert counts["offline"] == 1


def test_database_delegates_token_repo(temp_conn: sqlite3.Connection):
    db_path = temp_conn.execute("PRAGMA database_list").fetchone()[2]
    db = Database(db_path)
    with db.connect() as conn:
        tokens = db.get_tokens(conn)
    assert len(tokens) == 2

"""Isolate unit tests from local .env / Turso credentials."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_turso_env(monkeypatch: pytest.MonkeyPatch):
    for key in (
        "TURSO_DATABASE_URL",
        "TURSO_AUTH_TOKEN",
        "ALPHA_SERVERLESS",
        "ALPHA_PROXY_ENABLED",
    ):
        monkeypatch.delenv(key, raising=False)
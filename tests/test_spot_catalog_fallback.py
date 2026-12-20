from __future__ import annotations

from collector.client import BinanceClient
from collector.spot_universe import resolve_collectible_spot_pair


class _Row(dict):
    def __getitem__(self, key):
        return super().__getitem__(key)

    def keys(self):
        return super().keys()


def test_resolve_spot_pair_when_catalog_unavailable_uses_stored_pair():
    row = _Row(symbol="SOL", spot_pair="SOLUSDT", is_spot_only=1)
    assert resolve_collectible_spot_pair(row, set(), catalog_available=False) == "SOLUSDT"


def test_resolve_spot_pair_empty_catalog_requires_listing():
    row = _Row(symbol="SOL", spot_pair="SOLUSDT", is_spot_only=1)
    assert resolve_collectible_spot_pair(row, set(), catalog_available=True) is None


def test_binance_client_non_retryable_451():
    import httpx

    exc = httpx.HTTPStatusError(
        "451",
        request=httpx.Request("GET", "https://api.binance.com"),
        response=httpx.Response(451),
    )
    assert BinanceClient._non_retryable_http_error(exc) is True
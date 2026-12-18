from __future__ import annotations

from scorer.fp.features import load_hot_sectors

from collector.spot_universe import (
    best_spot_pair,
    cleanup_invalid_spot_pool_tokens,
    is_spot_pool_skip_symbol,
    is_usd_quoted_pair,
    preferred_spot_pair,
    resolve_collectible_spot_pair,
    spot_base_from_pair,
)


def test_load_hot_sectors_reads_fp_config():
    cfg = {"futures_probability": {"hot_sectors": {"AI": 0.9, "meme": 0.5}}}
    assert load_hot_sectors(cfg) == {"AI": 0.9, "MEME": 0.5}


def test_best_spot_pair_prefers_listed_usdt():
    trading = {"BAUSDT", "BATRY", "BAUSDC"}
    assert best_spot_pair("BA", ["BATRY", "BAUSDC", "BAUSDT"], trading) == "BAUSDT"


def test_best_spot_pair_pre_listing_prefers_usdt_quote():
    assert best_spot_pair("BA", ["BATRY", "BAUSDC", "BAUSDT"], set()) == "BAUSDT"


def test_resolve_collectible_spot_pair_none_when_not_listed():
    row = {"symbol": "BA", "spot_pair": "BATRY"}
    assert resolve_collectible_spot_pair(row, {"BTCUSDT"}) is None


def test_resolve_collectible_spot_pair_falls_back_to_usdt():
    row = {"symbol": "BA", "spot_pair": "BATRY"}
    assert resolve_collectible_spot_pair(row, {"BAUSDT"}) == "BAUSDT"


def test_skip_stablecoin_symbols():
    assert is_spot_pool_skip_symbol("USDT")
    assert is_spot_pool_skip_symbol("usd")
    assert is_spot_pool_skip_symbol("USDC")
    assert not is_spot_pool_skip_symbol("BA")


def test_preferred_spot_pair_skips_stablecoin_base():
    trading = {"USDTTRY", "USDTUSDC", "BTCUSDT"}
    assert preferred_spot_pair("USDT", trading) is None
    assert preferred_spot_pair("BTC", trading) == "BTCUSDT"


def test_best_spot_pair_ignores_fiat_when_usd_listed():
    trading = {"BAUSDT", "BATRY"}
    assert best_spot_pair("BA", ["BATRY", "BAUSDT"], trading) == "BAUSDT"


def test_best_spot_pair_skips_stablecoin():
    assert best_spot_pair("USDT", ["USDTTRY"], {"USDTTRY"}) == "USDTUSDT"
    row = {"symbol": "USDT", "spot_pair": "USDTTRY"}
    assert resolve_collectible_spot_pair(row, {"USDTTRY", "BTCUSDT"}) is None


def test_is_usd_quoted_pair():
    assert is_usd_quoted_pair("BTCUSDT")
    assert is_usd_quoted_pair("ETHUSDC")
    assert is_usd_quoted_pair("OPFDUSD")
    assert not is_usd_quoted_pair("BTCUSD")
    assert not is_usd_quoted_pair("ADAJPY")
    assert not is_usd_quoted_pair("DOGEUR")
    assert not is_usd_quoted_pair("USDTTRY")
    assert not is_usd_quoted_pair("BTCBNB")


def test_spot_base_from_pair_never_truncates_unknown_quote():
    assert spot_base_from_pair("BTCUSD") == "BTC"
    assert spot_base_from_pair("ADAJPY") == "ADA"
    assert spot_base_from_pair("DOGEUR") == "DOG"
    assert spot_base_from_pair("BTCU") is None
    assert spot_base_from_pair("UNKNOWN") is None


def test_spot_pair_assets_drive_base_and_quote_parsing():
    pair_assets = {
        "OPUSDT": {"base": "OP", "quote": "USDT"},
        "ETHUSDC": {"base": "ETH", "quote": "USDC"},
        "BTCUSD": {"base": "BTC", "quote": "USD"},
    }
    assert spot_base_from_pair("OPUSDT", pair_assets) == "OP"
    assert spot_base_from_pair("ETHUSDC", pair_assets) == "ETH"
    assert is_usd_quoted_pair("OPUSDT", pair_assets)
    assert is_usd_quoted_pair("ETHUSDC", pair_assets)
    assert not is_usd_quoted_pair("BTCUSD", pair_assets)

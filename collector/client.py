from __future__ import annotations

import os
import time
from typing import Any

import httpx

TOKEN_LIST_URL = (
    "https://www.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/cex/alpha/all/token/list"
)
DYNAMIC_INFO_URL = (
    "https://web3.binance.com/bapi/defi/v4/public/wallet-direct/buw/wallet/market/token/dynamic/info/ai"
)
KLINES_URL = "https://www.binance.com/bapi/defi/v1/public/alpha-trade/klines"
FUTURES_EXCHANGE_INFO_URL = "https://fapi.binance.com/fapi/v1/exchangeInfo"
SPOT_EXCHANGE_INFO_URL = "https://api.binance.com/api/v3/exchangeInfo"
SPOT_KLINES_URL = "https://api.binance.com/api/v3/klines"
FUTURES_KLINES_URL = "https://fapi.binance.com/fapi/v1/klines"
FUNDING_INFO_URL = "https://fapi.binance.com/fapi/v1/fundingInfo"
PREMIUM_INDEX_URL = "https://fapi.binance.com/fapi/v1/premiumIndex"
FUNDING_RATE_HISTORY_URL = "https://fapi.binance.com/fapi/v1/fundingRate"
OPEN_INTEREST_URL = "https://fapi.binance.com/fapi/v1/openInterest"
GLOBAL_LS_ACCOUNT_URL = "https://fapi.binance.com/futures/data/globalLongShortAccountRatio"
TOP_LS_POSITION_URL = "https://fapi.binance.com/futures/data/topLongShortPositionRatio"
DEFAULT_LS_PERIOD = "1h"


def compute_open_interest_notional(quantity: float | None, mark_price: float | None) -> float | None:
    """Convert USDT-M open interest contracts into USD notional value."""
    if quantity is None or mark_price is None:
        return None
    try:
        qty = float(quantity)
        price = float(mark_price)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    return qty * price

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) alpha-analytics/1.0",
    "Accept": "application/json",
}


def is_binance_geo_block(exc: BaseException) -> bool:
    """US/cloud IPs often get HTTP 451 from api.binance.com / fapi."""
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in {403, 451}
    text = str(exc)
    return "451" in text or "403 Forbidden" in text


class BinanceClient:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        collector_cfg = config.get("collector", {})
        self.max_retries = collector_cfg.get("max_retries", 3)
        self.retry_backoff = collector_cfg.get("retry_backoff_seconds", 2)
        self.request_delay = collector_cfg.get("request_delay_seconds", 0.3)
        self.request_timeout = float(collector_cfg.get("request_timeout_seconds", 20))
        self._futures_symbols: set[str] | None = None
        self._futures_unavailable = False
        self._futures_onboard_ms: dict[str, int] = {}
        self._spot_onboard_ms: dict[str, int] | None = None
        self._spot_trading_pairs: set[str] | None = None
        self._spot_pair_assets: dict[str, dict[str, str]] | None = None
        self._spot_exchange_info_ok: bool | None = None
        self._funding_intervals: dict[str, int] | None = None
        self._premium_index: dict[str, dict[str, Any]] | None = None
        proxy_cfg = config.get("proxy", {})
        use_env_proxy = bool(proxy_cfg.get("use_env"))
        proxies = None
        if proxy_cfg.get("enabled"):
            http_proxy = (proxy_cfg.get("http") or proxy_cfg.get("https") or "").strip()
            if not http_proxy and use_env_proxy:
                http_proxy = (
                    os.environ.get("https_proxy")
                    or os.environ.get("HTTPS_PROXY")
                    or os.environ.get("http_proxy")
                    or os.environ.get("HTTP_PROXY")
                    or ""
                ).strip()
            if http_proxy:
                proxies = http_proxy
        if not proxy_cfg.get("enabled") and not use_env_proxy:
            for key in (
                "http_proxy",
                "HTTP_PROXY",
                "https_proxy",
                "HTTPS_PROXY",
                "all_proxy",
                "ALL_PROXY",
            ):
                os.environ.pop(key, None)
        self._client = httpx.Client(
            timeout=self.request_timeout,
            headers=DEFAULT_HEADERS,
            proxy=proxies,
            follow_redirects=True,
            trust_env=False,
        )

    def close(self) -> None:
        self._client.close()

    @staticmethod
    def _non_retryable_http_error(exc: Exception) -> bool:
        if isinstance(exc, httpx.HTTPStatusError):
            return exc.response.status_code in {400, 403, 404, 418, 451}
        return False

    is_binance_geo_block = staticmethod(is_binance_geo_block)

    def spot_exchange_catalog_available(self) -> bool:
        """False when exchangeInfo failed (e.g. HTTP 451); do not treat as empty market."""
        if self._spot_exchange_info_ok is None:
            self.load_spot_pair_assets()
        return self._spot_exchange_info_ok is True

    def _request_json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                response = self._client.request(method, url, **kwargs)
                response.raise_for_status()
                payload = response.json()
                if not payload.get("success", True) and payload.get("code") not in {
                    "000000",
                    0,
                    "0",
                    None,
                }:
                    raise RuntimeError(f"API error: {payload.get('message') or payload}")
                if self.request_delay:
                    time.sleep(self.request_delay)
                return payload
            except Exception as exc:
                last_error = exc
                if self._non_retryable_http_error(exc) or attempt + 1 >= self.max_retries:
                    break
                time.sleep(self.retry_backoff * (attempt + 1))
        raise RuntimeError(f"Request failed for {url}: {last_error}") from last_error

    def _request_futures_json(self, method: str, url: str, **kwargs: Any) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                response = self._client.request(method, url, **kwargs)
                response.raise_for_status()
                payload = response.json()
                if self.request_delay:
                    time.sleep(self.request_delay)
                return payload
            except Exception as exc:
                last_error = exc
                if self._non_retryable_http_error(exc) or attempt + 1 >= self.max_retries:
                    break
                time.sleep(self.retry_backoff * (attempt + 1))
        raise RuntimeError(f"Futures request failed for {url}: {last_error}") from last_error

    def fetch_token_list(self) -> list[dict[str, Any]]:
        payload = self._request_json("GET", TOKEN_LIST_URL)
        return payload.get("data") or []

    def fetch_dynamic_info(self, chain_id: str, contract_address: str) -> dict[str, Any]:
        payload = self._request_json(
            "GET",
            DYNAMIC_INFO_URL,
            params={"chainId": chain_id, "contractAddress": contract_address},
        )
        return payload.get("data") or {}

    def fetch_klines(
        self,
        alpha_id: str,
        interval: str = "1h",
        limit: int = 500,
        *,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> list[list[Any]]:
        symbol = f"{alpha_id}USDT"
        params: dict[str, Any] = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_time_ms is not None:
            params["startTime"] = int(start_time_ms)
        if end_time_ms is not None:
            params["endTime"] = int(end_time_ms)
        payload = self._request_json(
            "GET",
            KLINES_URL,
            params=params,
        )
        return payload.get("data") or []

    def fetch_klines_range(
        self,
        alpha_id: str,
        *,
        interval: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 500,
    ) -> list[list[Any]]:
        return self._fetch_klines_paginated(
            lambda st, et, lim: self.fetch_klines(
                alpha_id,
                interval=interval,
                limit=lim,
                start_time_ms=st,
                end_time_ms=et,
            ),
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
            limit=limit,
        )

    def fetch_spot_klines(
        self,
        spot_pair: str,
        *,
        interval: str = "1h",
        limit: int = 500,
        start_time_ms: int | None = None,
        end_time_ms: int | None = None,
    ) -> list[list[Any]]:
        symbol = spot_pair.upper()
        params: dict[str, Any] = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_time_ms is not None:
            params["startTime"] = int(start_time_ms)
        if end_time_ms is not None:
            params["endTime"] = int(end_time_ms)
        payload = self._request_futures_json(
            "GET",
            SPOT_KLINES_URL,
            params=params,
        )
        return payload if isinstance(payload, list) else []

    def fetch_spot_klines_range(
        self,
        spot_pair: str,
        *,
        interval: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 1000,
    ) -> list[list[Any]]:
        return self._fetch_klines_paginated(
            lambda st, et, lim: self.fetch_spot_klines(
                spot_pair,
                interval=interval,
                limit=lim,
                start_time_ms=st,
                end_time_ms=et,
            ),
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
            limit=limit,
        )

    def fetch_futures_klines_range(
        self,
        symbol: str,
        *,
        interval: str,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 1000,
    ) -> list[list[Any]]:
        fut_symbol = f"{symbol.upper()}USDT"

        def _fetch(st: int, et: int, lim: int) -> list[list[Any]]:
            payload = self._request_futures_json(
                "GET",
                FUTURES_KLINES_URL,
                params={
                    "symbol": fut_symbol,
                    "interval": interval,
                    "limit": lim,
                    "startTime": st,
                    "endTime": et,
                },
            )
            return payload if isinstance(payload, list) else []

        return self._fetch_klines_paginated(
            _fetch,
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
            limit=limit,
        )

    def fetch_funding_rate_history_range(
        self,
        symbol: str,
        *,
        start_time_ms: int,
        end_time_ms: int,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        fut_symbol = f"{symbol.upper()}USDT"
        out: list[dict[str, Any]] = []
        cursor = int(start_time_ms)
        end_ms = int(end_time_ms)
        while cursor <= end_ms:
            payload = self._request_futures_json(
                "GET",
                FUNDING_RATE_HISTORY_URL,
                params={
                    "symbol": fut_symbol,
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": limit,
                },
            )
            if not isinstance(payload, list) or not payload:
                break
            out.extend(payload)
            last_time = int(payload[-1].get("fundingTime") or 0)
            if last_time <= cursor:
                break
            cursor = last_time + 1
            if len(payload) < limit:
                break
        return out

    def _fetch_klines_paginated(
        self,
        fetch_page,
        *,
        start_time_ms: int,
        end_time_ms: int,
        limit: int,
    ) -> list[list[Any]]:
        out: list[list[Any]] = []
        cursor = int(start_time_ms)
        end_ms = int(end_time_ms)
        while cursor <= end_ms:
            page = fetch_page(cursor, end_ms, limit)
            if not page:
                break
            out.extend(page)
            try:
                last_open = int(page[-1][0])
            except (IndexError, TypeError, ValueError):
                break
            next_cursor = last_open + 1
            if next_cursor <= cursor:
                break
            cursor = next_cursor
            if len(page) < limit:
                break
        return out

    def load_futures_symbols(self, *, allow_empty: bool = False) -> set[str] | None:
        """Load TRADING futures symbols. Returns None if API failed (do not treat as no-futures)."""
        if self._futures_symbols is not None:
            return self._futures_symbols
        if self._futures_unavailable and not allow_empty:
            return None
        try:
            payload = self._request_futures_json("GET", FUTURES_EXCHANGE_INFO_URL)
            symbols: set[str] = set()
            onboard: dict[str, int] = {}
            for item in payload.get("symbols", []):
                if item.get("status") != "TRADING":
                    continue
                sym = str(item["symbol"]).upper()
                symbols.add(sym)
                raw = item.get("onboardDate")
                if raw not in (None, ""):
                    onboard[sym] = int(raw)
            self._futures_onboard_ms = onboard
        except Exception as exc:
            self._futures_unavailable = is_binance_geo_block(exc)
            if allow_empty:
                self._futures_symbols = set()
                return self._futures_symbols
            return None
        if not symbols and not allow_empty:
            return None
        self._futures_symbols = symbols
        return self._futures_symbols

    def load_spot_trading_pairs(self) -> set[str]:
        """All TRADING spot pairs from exchangeInfo."""
        if self._spot_trading_pairs is not None:
            return self._spot_trading_pairs
        self.load_spot_pair_assets()
        return self._spot_trading_pairs or set()

    def load_spot_pair_assets(self) -> dict[str, dict[str, str]]:
        """TRADING spot pair -> base/quote assets from exchangeInfo."""
        if self._spot_pair_assets is not None:
            return self._spot_pair_assets
        try:
            payload = self._request_futures_json("GET", SPOT_EXCHANGE_INFO_URL)
            pairs: set[str] = set()
            assets: dict[str, dict[str, str]] = {}
            for item in payload.get("symbols", []):
                if item.get("status") != "TRADING" or not item.get("symbol"):
                    continue
                pair = str(item["symbol"]).upper()
                base = str(item.get("baseAsset") or "").upper()
                quote = str(item.get("quoteAsset") or "").upper()
                pairs.add(pair)
                if base and quote:
                    assets[pair] = {"base": base, "quote": quote}
            self._spot_trading_pairs = pairs
            self._spot_pair_assets = assets
            self._spot_exchange_info_ok = True
        except Exception:
            self._spot_exchange_info_ok = False
            # Do not cache empty sets — callers must not infer "unlisted" from API failure.
        return self._spot_pair_assets or {}

    def load_spot_onboard_dates(self) -> dict[str, int]:
        """TRADING USDT spot pairs. Value is onboard ms when available, else 0."""
        if self._spot_exchange_info_ok is False:
            return {}
        if self._spot_onboard_ms is not None:
            return self._spot_onboard_ms
        try:
            payload = self._request_futures_json("GET", SPOT_EXCHANGE_INFO_URL)
            onboard: dict[str, int] = {}
            for item in payload.get("symbols", []):
                if item.get("status") != "TRADING":
                    continue
                sym = str(item["symbol"]).upper()
                if not sym.endswith("USDT"):
                    continue
                raw = item.get("onboardDate")
                onboard[sym] = int(raw) if raw not in (None, "") else 0
            self._spot_onboard_ms = onboard
        except Exception:
            # Do not cache empty dict — callers cannot distinguish failure from no pairs.
            pass
        return self._spot_onboard_ms or {}

    def get_spot_onboard_iso(self, symbol: str) -> str | None:
        from db.models import onboard_ms_to_iso

        ms = self.load_spot_onboard_dates().get(f"{symbol.upper()}USDT")
        return onboard_ms_to_iso(ms)

    def get_futures_onboard_iso(self, symbol: str) -> str | None:
        from db.models import onboard_ms_to_iso

        if self.load_futures_symbols() is None:
            return None
        ms = self._futures_onboard_ms.get(f"{symbol.upper()}USDT")
        return onboard_ms_to_iso(ms)

    def futures_symbols_loaded(self) -> bool:
        return self._futures_symbols is not None and len(self._futures_symbols) > 0

    def has_futures(self, symbol: str) -> bool | None:
        """True/False if futures list loaded; None if load failed."""
        futures_symbols = self.load_futures_symbols()
        if futures_symbols is None:
            return None
        return f"{symbol.upper()}USDT" in futures_symbols

    def load_funding_intervals(self) -> dict[str, int]:
        if self._funding_intervals is not None:
            return self._funding_intervals
        try:
            payload = self._request_futures_json("GET", FUNDING_INFO_URL)
            items = payload if isinstance(payload, list) else []
            self._funding_intervals = {
                str(item["symbol"]).upper(): int(item["fundingIntervalHours"])
                for item in items
                if item.get("symbol") and item.get("fundingIntervalHours") is not None
            }
        except Exception:
            self._funding_intervals = {}
        return self._funding_intervals

    def load_premium_index(self) -> dict[str, dict[str, Any]]:
        if self._premium_index is not None:
            return self._premium_index
        try:
            payload = self._request_futures_json("GET", PREMIUM_INDEX_URL)
            if isinstance(payload, list):
                self._premium_index = {
                    str(item["symbol"]).upper(): item for item in payload if item.get("symbol")
                }
            elif isinstance(payload, dict) and payload.get("symbol"):
                symbol = str(payload["symbol"]).upper()
                self._premium_index = {symbol: payload}
            else:
                self._premium_index = {}
        except Exception:
            self._premium_index = {}
        return self._premium_index

    def get_premium_for_symbol(self, fut_symbol: str) -> dict[str, Any] | None:
        cached = self.load_premium_index().get(fut_symbol)
        if cached:
            return cached
        try:
            payload = self._request_futures_json(
                "GET",
                PREMIUM_INDEX_URL,
                params={"symbol": fut_symbol},
            )
            if isinstance(payload, dict) and payload.get("symbol"):
                symbol = str(payload["symbol"]).upper()
                if self._premium_index is not None:
                    self._premium_index[symbol] = payload
                return payload
        except Exception:
            return None
        return None

    def fetch_last_settled_funding_rate(self, symbol: str) -> float | None:
        fut_symbol = f"{symbol.upper()}USDT"
        try:
            payload = self._request_futures_json(
                "GET",
                FUNDING_RATE_HISTORY_URL,
                params={"symbol": fut_symbol, "limit": 1},
            )
            if isinstance(payload, list) and payload:
                rate_raw = payload[0].get("fundingRate")
                if rate_raw not in (None, ""):
                    return float(rate_raw)
        except Exception:
            return None
        return None

    def fetch_open_interest_quantity(self, symbol: str) -> float | None:
        fut_symbol = f"{symbol.upper()}USDT"
        try:
            payload = self._request_futures_json(
                "GET", OPEN_INTEREST_URL, params={"symbol": fut_symbol}
            )
            if isinstance(payload, dict):
                raw = payload.get("openInterest")
                return float(raw) if raw not in (None, "") else None
        except Exception:
            return None
        return None

    def fetch_open_interest_value(self, symbol: str) -> float | None:
        """USDT-M open interest notional: contracts × mark price."""
        quantity = self.fetch_open_interest_quantity(symbol)
        fut_symbol = f"{symbol.upper()}USDT"
        premium = self.get_premium_for_symbol(fut_symbol) or {}
        raw_px = premium.get("markPrice") or premium.get("indexPrice") or premium.get("lastPrice")
        try:
            mark_price = float(raw_px) if raw_px not in (None, "") else None
        except (TypeError, ValueError):
            mark_price = None
        return compute_open_interest_notional(quantity, mark_price)

    def _fetch_long_short_ratio(self, url: str, symbol: str) -> float | None:
        fut_symbol = f"{symbol.upper()}USDT"
        try:
            payload = self._request_futures_json(
                "GET",
                url,
                params={"symbol": fut_symbol, "period": DEFAULT_LS_PERIOD, "limit": 1},
            )
            if isinstance(payload, list) and payload:
                raw = payload[0].get("longShortRatio")
                return float(raw) if raw not in (None, "") else None
        except Exception:
            return None
        return None

    def fetch_long_short_account_ratio(self, symbol: str) -> float | None:
        """Global accounts long/short ratio (人数多空比)."""
        return self._fetch_long_short_ratio(GLOBAL_LS_ACCOUNT_URL, symbol)

    def fetch_long_short_position_ratio(self, symbol: str) -> float | None:
        """Top-trader position long/short ratio (持仓量多空比)."""
        return self._fetch_long_short_ratio(TOP_LS_POSITION_URL, symbol)

    def get_futures_funding(
        self,
        symbol: str,
        *,
        include_settled_rate: bool = True,
    ) -> dict[str, Any]:
        futures_flag = self.has_futures(symbol)
        if futures_flag is not True:
            return {}
        fut_symbol = f"{symbol.upper()}USDT"
        premium = self.get_premium_for_symbol(fut_symbol)

        funding_rate = None
        next_funding_time = None
        if premium:
            rate_raw = premium.get("lastFundingRate")
            funding_rate = float(rate_raw) if rate_raw not in (None, "") else None
            next_ms = premium.get("nextFundingTime")
            if next_ms not in (None, ""):
                from datetime import datetime

                from db.timezone import APP_TZ

                next_funding_time = (
                    datetime.fromtimestamp(int(next_ms) / 1000, tz=APP_TZ)
                    .replace(microsecond=0)
                    .isoformat()
                )

        last_funding_rate = (
            self.fetch_last_settled_funding_rate(symbol) if include_settled_rate else None
        )
        intervals = self.load_funding_intervals()
        return {
            "funding_rate": funding_rate,
            "last_funding_rate": last_funding_rate,
            "funding_interval_hours": intervals.get(fut_symbol, 8),
            "next_funding_time": next_funding_time,
            "futures_open_interest": self.fetch_open_interest_value(symbol),
            "futures_ls_account_ratio": self.fetch_long_short_account_ratio(symbol),
            "futures_ls_position_ratio": self.fetch_long_short_position_ratio(symbol),
        }

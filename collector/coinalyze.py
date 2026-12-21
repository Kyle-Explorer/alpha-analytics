"""Optional, cycle-scoped fallback for Binance USDT perpetual observations."""

from __future__ import annotations

import json
import math
import os
import time
from collections import deque
from pathlib import Path

import httpx

from collector.log import get_logger

logger = get_logger("coinalyze")
RATE = "funding_rate"
OI = "futures_open_interest"
RATIO = "futures_ls_account_ratio"
ENDPOINTS = {RATE: "predicted-funding-rate", OI: "open-interest", RATIO: "long-short-ratio-history"}
POSITION = "futures_ls_position_ratio"


def _key():
    key = os.getenv("COINALYZE_API_KEY", "").strip()
    path = os.getenv("COINALYZE_API_KEY_FILE")
    if not key and path:
        try:
            key = Path(path).expanduser().read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            logger.warning("Coinalyze key file unavailable")
    return key if key.isascii() and key.isprintable() else ""


class FuturesFallback:
    def __init__(self):
        self.client = None
        self.markets = None
        self.cache = {}
        self.calls = deque()
        self.pause_until = 0
        self.errors = self.limited = 0

    def close(self):
        if self.client:
            self.client.close()

    def _get(self, endpoint, symbols=(), **params):
        # Quota is per symbol, even when batched. Leave headroom and never
        # sleep in the primary collector. Stop using a bad key for this run.
        now = time.monotonic()
        while self.calls and self.calls[0] <= now - 61:
            self.calls.popleft()
        cost = len(symbols) or 1
        if now < self.pause_until or len(self.calls) + cost > 36:
            self.limited += cost
            return []
        if symbols:
            params["symbols"] = ",".join(symbols)
        self.calls.extend([now] * cost)
        try:
            response = self.client.get(endpoint, params=params)
            if response.status_code in (401, 403):
                self.pause_until = math.inf
            if response.status_code == 429:
                retry = response.headers.get("Retry-After", "")
                self.pause_until = time.monotonic() + max(61, int(retry) if retry.isdigit() else 61)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, list):
                return [r for r in data if isinstance(r, dict)]
        except (httpx.HTTPError, ValueError, OverflowError):
            pass
        self.errors += 1
        self.pause_until = max(self.pause_until, time.monotonic() + 15)
        logger.warning("Coinalyze %s unavailable", endpoint)
        return []

    def _load(self):
        if self.markets is not None:
            return
        self.markets = {}
        key = _key()
        if not key:
            return
        self.client = httpx.Client(base_url="https://api.coinalyze.net/v1/",
                                   headers={"api_key": key}, trust_env=False,
                                   follow_redirects=False, timeout=5)
        for row in self._get("future-markets"):
            pair = row.get("symbol_on_exchange")
            if (row.get("exchange") == "A" and row.get("is_perpetual") is True
                    and row.get("quote_asset") == "USDT" and isinstance(pair, str)
                    and pair.endswith("USDT") and row.get("symbol") == pair + "_PERP.A"):
                self.markets[pair[:-4]] = row["symbol"]

    @staticmethod
    def _point(row, field, now):
        try:
            if field == RATIO:
                point = max(row["history"], key=lambda p: int(p["t"]))
                value, ts = float(point["r"]), int(point["t"])
            else:
                value, ts = float(row["value"]), int(row["update"]) // 1000
                if field == RATE:
                    value /= 100  # percent -> fraction, same as premiumIndex
            if (not math.isfinite(value) or (field != RATE and value < 0)
                    or not -30 <= now - ts <= (900 if field == RATIO else 300)):
                return None
            return value, ts, now
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    def _fetch(self, symbols, fields):
        for field in fields:
            now = int(time.time())
            params = {"convert_to_usd": "true"} if field == OI else {}
            if field == RATIO:
                params = {"interval": "5min", "from": now - 900, "to": now}
            for row in self._get(ENDPOINTS[field], symbols, **params):
                sym = row.get("symbol")
                if sym in symbols:
                    point = self._point(row, field, int(time.time()))
                    if point:
                        self.cache.setdefault(sym, {})[field] = point

    def supplement(self, snapshot, base, *, catalog_ok, upcoming=()):
        """Merge only missing fields. No match in a third-party catalog proves nothing."""
        if snapshot["has_futures"] == 0:
            return
        missing = [field for field in ENDPOINTS if snapshot.get(field) is None]
        if not missing:
            return
        self._load()
        symbol = self.markets.get(base)
        if not symbol:
            return
        snapshot["has_futures"] = 1
        if symbol not in self.cache:
            batch = [symbol]
            # Use the remaining budget for whole rows before starting a new batch.
            remaining = 36 - sum(ts > time.monotonic() - 61 for ts in self.calls)
            limit = min(10, remaining // len(missing))
            if limit == 0:
                self.limited += len(missing)
                return
            # Only prefetch when the whole Binance catalog is unavailable.
            if not catalog_ok and limit > 1:
                for name in upcoming:
                    other = self.markets.get(name)
                    if other and other not in self.cache and other not in batch:
                        batch.append(other)
                        if len(batch) == limit:
                            break
            self._fetch(batch, missing)
        received = {}
        for field, (value, ts, at) in self.cache.get(symbol, {}).items():
            if field in missing and time.time() - ts <= (900 if field == RATIO else 300):
                snapshot[field] = value
                received[field] = {"observed": ts, "received": at}
        if received:
            snapshot["futures_provenance"] = json.dumps(
                {"source": "coinalyze", "symbol": symbol, "fields": received},
                separators=(",", ":"),
            )


def observe(stats, snapshot):
    flag = snapshot["has_futures"]
    if flag is None:
        stats["unknown"] += 1
    if flag == 1:
        stats["contracts"] += 1
        for field in (*ENDPOINTS, POSITION):
            if snapshot.get(field) is not None:
                stats[field] += 1
        if all(snapshot.get(field) is not None for field in ENDPOINTS):
            stats["complete_core"] += 1
        if snapshot.get("futures_provenance"):
            stats["fallback"] += 1

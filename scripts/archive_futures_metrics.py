"""Keep Binance Vision daily USDT-M metrics in a local research-only SQLite file."""

import argparse
import csv
import io
import math
import re
import sqlite3
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "https://data.binance.vision/data/futures/um/daily/metrics"
FIELDS = ("sum_open_interest_value", "count_long_short_ratio", "sum_toptrader_long_short_ratio")


def import_day(conn, pair, day, payload):
    received = datetime.now(timezone.utc).isoformat()
    observations = {}
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        info, = archive.infolist()
        if info.file_size > 2_000_000:
            raise ValueError("Oversized metrics file")
        with archive.open(info) as stream:
            for row in csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig")):
                stamp = datetime.strptime(row["create_time"], "%Y-%m-%d %H:%M:%S")
                if row["symbol"] != pair or stamp.date() != day:
                    raise ValueError("Unexpected symbol or day")
                values = tuple(float(row[k]) if row[k] else None for k in FIELDS)
                if any(v is not None and (not math.isfinite(v) or v < 0) for v in values):
                    raise ValueError("Invalid metric")
                observations[stamp.replace(tzinfo=timezone.utc).isoformat()] = values
    if not observations:
        raise ValueError("Empty metrics file")
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_metrics (
                symbol TEXT, observed_utc TEXT, first_seen_utc TEXT, oi_usd REAL,
                account_ratio REAL, top_position_ratio REAL,
                PRIMARY KEY(symbol, observed_utc)
            )
        """)
        before = conn.total_changes
        conn.executemany("INSERT OR IGNORE INTO daily_metrics VALUES (?,?,?,?,?,?)",
                         [(pair, t, received, *values) for t, values in sorted(observations.items())])
        return conn.total_changes - before


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("pairs", nargs="+", type=str.upper)
    args = parser.parse_args()
    if args.day >= datetime.now(timezone.utc).date():
        parser.error("Specify a completed UTC day")
    if not all(re.fullmatch("[A-Z0-9]{1,30}USDT", p) for p in args.pairs):
        parser.error("Use Binance USDT symbols, e.g. BTCUSDT")
    path = ROOT / "data" / "research" / "binance_metrics.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        with httpx.Client(timeout=20, trust_env=False) as client:
            for pair in dict.fromkeys(args.pairs):
                url = f"{BASE_URL}/{pair}/{pair}-metrics-{args.day}.zip"
                response = client.get(url).raise_for_status()
                print(pair, import_day(conn, pair, args.day, response.content), "new observations")
    finally:
        conn.close()


if __name__ == "__main__":
    main()

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Literal

import pandas as pd

from db.timezone import APP_TZ

GENESIS_DATE = date(2009, 1, 3)
FORMULA_VERSION = "v1"
CostBasis = Literal["geometric", "arithmetic"]


def coin_age_days(d: date | datetime | pd.Timestamp | str) -> int:
    if isinstance(d, str):
        d = pd.Timestamp(d).date()
    elif isinstance(d, pd.Timestamp):
        d = d.date()
    elif isinstance(d, datetime):
        d = d.date()
    return max(1, (d - GENESIS_DATE).days)


def growth_value(coin_age: int) -> float:
    return 10 ** (5.84 * math.log10(float(coin_age)) - 17.01)


def rolling_ma200(prices: pd.Series) -> pd.Series:
    return prices.rolling(window=200, min_periods=200).mean()


def rolling_gma200(prices: pd.Series) -> pd.Series:
    log_prices = prices.apply(lambda x: math.log(x) if x and x > 0 else float("nan"))
    return log_prices.rolling(window=200, min_periods=200).mean().apply(
        lambda x: math.exp(x) if pd.notna(x) else float("nan")
    )


def compute_ahr999_series(
    df: pd.DataFrame,
    *,
    cost_basis: CostBasis = "geometric",
) -> pd.DataFrame:
    """Expect columns: date, btc_close."""
    out = df.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.date
    out = out.sort_values("date").reset_index(drop=True)
    prices = out["btc_close"].astype(float)
    out["btc_ma200"] = rolling_ma200(prices)
    out["btc_gma200"] = rolling_gma200(prices)
    out["growth_value"] = out["date"].apply(lambda d: growth_value(coin_age_days(d)))
    basis = out["btc_gma200"] if cost_basis == "geometric" else out["btc_ma200"]
    out["ahr999"] = (prices / basis) * (prices / out["growth_value"])
    out.loc[basis.isna() | out["growth_value"].isna(), "ahr999"] = float("nan")
    out["formula_version"] = FORMULA_VERSION
    return out


def daily_rows_from_computed(df: pd.DataFrame, *, source: str = "binance") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        if pd.isna(row.get("ahr999")):
            continue
        rows.append(
            {
                "date": date_to_iso(row["date"]),
                "btc_close": float(row["btc_close"]),
                "btc_ma200": None if pd.isna(row.get("btc_ma200")) else float(row["btc_ma200"]),
                "btc_gma200": None if pd.isna(row.get("btc_gma200")) else float(row["btc_gma200"]),
                "growth_value": float(row["growth_value"]),
                "ahr999": float(row["ahr999"]),
                "formula_version": row.get("formula_version", FORMULA_VERSION),
                "source": source,
            }
        )
    return rows


def date_to_iso(d: date | datetime) -> str:
    if isinstance(d, datetime):
        return d.astimezone(APP_TZ).replace(microsecond=0).date().isoformat()
    return d.isoformat()

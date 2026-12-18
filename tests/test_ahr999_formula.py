from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from macro.ahr999_formula import (
    coin_age_days,
    compute_ahr999_series,
    growth_value,
)


def test_coin_age_days():
    assert coin_age_days(date(2010, 1, 3)) >= 365


def test_growth_value_positive():
    assert growth_value(5000) > 0


def test_compute_ahr999_series_geometric():
    dates = pd.date_range("2024-01-01", periods=220, freq="D")
    prices = pd.Series(range(30000, 30000 + 220), dtype=float)
    df = pd.DataFrame({"date": dates, "btc_close": prices})
    out = compute_ahr999_series(df, cost_basis="geometric")
    assert out["ahr999"].notna().sum() == len(out) - 199
    assert out["btc_gma200"].notna().sum() >= 1


def test_compute_ahr999_series_arithmetic():
    dates = pd.date_range("2024-01-01", periods=220, freq="D")
    prices = pd.Series([50000.0] * 220)
    df = pd.DataFrame({"date": dates, "btc_close": prices})
    out = compute_ahr999_series(df, cost_basis="arithmetic")
    last = out.iloc[-1]
    assert last["btc_ma200"] == pytest.approx(50000.0)
    assert last["ahr999"] == pytest.approx((1.0) * (50000.0 / last["growth_value"]))

from __future__ import annotations

import pandas as pd
import pytest

from macro.ahr999 import (
    DEFAULT_CSV,
    daily_series_to_df,
    filter_turning_points,
    load_turning_points_csv,
    summarize_turning_points,
    turning_points_from_db_rows,
)
from macro.ahr999 import POINT_TYPE_HIGH, POINT_TYPE_LOW


def test_load_turning_points_csv_has_expected_rows():
    df = load_turning_points_csv()
    assert len(df) >= 15
    assert df["date"].is_monotonic_increasing


def test_turning_points_from_db_rows():
    rows = [
        {
            "date": "2021-02-21",
            "date_precision": "day",
            "point_type": POINT_TYPE_HIGH,
            "is_extreme": 1,
            "ahr999": 9.25,
            "btc_price": 56378,
            "btc_price_date": "2021-02-21",
            "related_btc_price": None,
            "related_btc_date": None,
            "ahr999_btc_ratio": None,
            "note": "",
        }
    ]
    df = turning_points_from_db_rows(rows)
    assert len(df) == 1
    assert bool(df.iloc[0]["is_extreme"]) is True


def test_filter_and_summarize():
    df = load_turning_points_csv()
    highs = filter_turning_points(df, point_type=POINT_TYPE_HIGH)
    assert (highs["point_type"] == POINT_TYPE_HIGH).all()
    summary = summarize_turning_points(df)
    assert summary["total_count"] == len(df)


def test_daily_series_to_df():
    rows = [{"date": "2024-01-01", "ahr999": 1.0, "btc_close": 42000}]
    df = daily_series_to_df(rows)
    assert len(df) == 1


def test_default_csv_exists():
    assert DEFAULT_CSV.exists()

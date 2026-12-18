from __future__ import annotations

import pandas as pd

from dashboard.tabs.ahr999_cycle import _format_date, build_daily_ahr999_chart


def test_format_date_handles_nat():
    assert _format_date(pd.NaT) == "—"


def test_build_daily_ahr999_chart_empty():
    fig = build_daily_ahr999_chart(pd.DataFrame(), pd.DataFrame(), thresholds={"extreme_low": 0.45, "high": 1.2})
    assert fig.layout.height == 520


def test_build_daily_ahr999_chart_marks_turning_points():
    daily = pd.DataFrame(
        {
            "date": pd.to_datetime(["2011-02-01", "2011-02-02", "2011-02-03"]),
            "ahr999": [4.4, 5.6, 1.1],
            "btc_close": [0.6, 0.7, 0.8],
        }
    )
    turning = pd.DataFrame(
        {
            "date": pd.to_datetime(["2011-02-02"]),
            "ahr999": [5.6],
            "point_type": ["高点"],
            "is_extreme": [True],
        }
    )
    fig = build_daily_ahr999_chart(daily, turning, thresholds={"extreme_low": 0.45, "high": 1.2})
    names = [trace.name for trace in fig.data]
    assert "AHR999" in names
    assert "BTC 收盘" in names
    assert "高点" in names

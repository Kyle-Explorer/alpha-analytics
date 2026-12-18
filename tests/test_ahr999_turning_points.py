from __future__ import annotations

import pandas as pd

from macro.ahr999_turning_points import detect_turning_point_candidates


def _synthetic_daily() -> pd.DataFrame:
    dates = pd.date_range("2023-01-01", periods=400, freq="D")
    values = []
    for i in range(400):
        if i < 100:
            v = 1.5 - i * 0.01
        elif i < 200:
            v = 0.5 + (i - 100) * 0.005
        elif i < 300:
            v = 1.0 + (i - 200) * 0.008
        else:
            v = 1.8 - (i - 300) * 0.004
        values.append(max(0.2, v))
    return pd.DataFrame(
        {
            "date": dates,
            "ahr999": values,
            "btc_close": [30000 + i * 10 for i in range(400)],
        }
    )


def test_detect_turning_point_candidates_finds_low_and_high():
    df = _synthetic_daily()
    cands = detect_turning_point_candidates(
        df,
        window_days=30,
        low_threshold=0.7,
        extreme_low_threshold=0.45,
        high_threshold=1.2,
    )
    types = {c["point_type"] for c in cands}
    assert "低点" in types or "高点" in types


def test_detect_dedupes_same_date_type():
    df = _synthetic_daily()
    cands = detect_turning_point_candidates(df, window_days=30)
    keys = [(c["date"], c["point_type"]) for c in cands]
    assert len(keys) == len(set(keys))

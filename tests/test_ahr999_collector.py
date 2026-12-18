from __future__ import annotations

from unittest.mock import patch

import pandas as pd

from collector.ahr999_collector import collect_ahr999
from collector.ahr999_coinglass import normalize_coinglass_date, rows_from_chart_payload


def test_normalize_coinglass_date():
    assert normalize_coinglass_date("2011/02/01") == "2011-02-01"
    assert normalize_coinglass_date("2026-08-31") == "2026-08-31"


def test_rows_from_chart_payload():
    payload = {
        "dates": ["2011/02/01", "2011/02/02"],
        "avg": [0.1365, 0.1383],
        "btc": ["0.626", 0.713],
        "ahr999": [4.44, 5.64],
    }
    rows = rows_from_chart_payload(payload)
    assert len(rows) == 2
    assert rows[0]["date"] == "2011-02-01"
    assert rows[0]["source"] == "coinglass"
    assert rows[0]["btc_close"] == 0.626
    assert rows[0]["coinglass_ahr999"] == 4.44


@patch("collector.ahr999_collector.import_csv_turning_points", return_value=0)
@patch("collector.ahr999_collector.fetch_coinglass_ahr999_history")
def test_collect_ahr999_writes_daily(mock_fetch, _mock_import, tmp_path):
    cfg = tmp_path / "config.yaml"
    db_path = tmp_path / "test.db"
    cfg.write_text(
        f"""
database:
  path: {db_path}
ahr999:
  enabled: true
  turning_points:
    window_days: 2
    low_threshold: 0.7
    extreme_low_threshold: 0.45
    high_threshold: 1.2
proxy:
  enabled: false
""".strip(),
        encoding="utf-8",
    )
    mock_fetch.return_value = [
        {
            "date": "2011-02-01",
            "btc_close": 0.626,
            "btc_ma200": 0.1365,
            "btc_gma200": 0.1365,
            "growth_value": None,
            "ahr999": 4.44,
            "formula_version": "coinglass",
            "source": "coinglass",
            "coinglass_ahr999": 4.44,
            "calibration_delta": 0.0,
        }
    ]
    stats = collect_ahr999(cfg, skip_candidates=True)
    assert stats["daily_rows"] == 1
    assert stats["first_date"] == "2011-02-01"

    from db.models import get_db

    db = get_db({"database": {"path": str(db_path)}})
    with db.connect() as conn:
        rows = db.get_ahr999_daily_series(conn)
    assert len(rows) == 1
    assert rows[0]["source"] == "coinglass"
    assert rows[0]["ahr999"] == 4.44

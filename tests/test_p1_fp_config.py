from __future__ import annotations

from scorer.fp.config import bell_curves, score_penalties
from db.models import load_config


def test_bell_curves_defaults_without_config():
    curves = bell_curves(None)
    assert curves["volume_cv"]["peak_start"] == 0.15
    assert curves["listing_age"]["high"] == 240


def test_bell_curves_merge_from_config():
    config = {
        "futures_probability": {
            "bell_curves": {
                "volume_cv": {"peak_start": 0.2},
            }
        }
    }
    curves = bell_curves(config)
    assert curves["volume_cv"]["peak_start"] == 0.2
    assert curves["volume_cv"]["peak_end"] == 0.55


def test_score_penalties_from_config():
    config = load_config()
    penalties = score_penalties(config)
    assert penalties["weak_price_momentum"]["points"] == 5
    assert penalties["extreme_volatility"]["feature_threshold"] == 0.1

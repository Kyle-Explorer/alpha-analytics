"""Backward-compatible entrypoint for Futures Probability scoring."""
from __future__ import annotations

from scorer.fp import optimize_weights, run_backtest, score_futures_probability, snapshot_value
from scorer.fp.cli import main

__all__ = [
    "main",
    "optimize_weights",
    "run_backtest",
    "score_futures_probability",
    "snapshot_value",
]

if __name__ == "__main__":
    main()

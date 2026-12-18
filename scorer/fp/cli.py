from __future__ import annotations

import argparse
import json
from pathlib import Path

from scorer.fp.backtest import optimize_weights, run_backtest
from scorer.fp.scoring import score_futures_probability

def main() -> None:
    parser = argparse.ArgumentParser(description="Futures Probability scorer")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--backtest", action="store_true")
    parser.add_argument("--optimize-weights", action="store_true")
    parser.add_argument("--iterations", type=int, default=40)
    args = parser.parse_args()

    if args.backtest:
        result = run_backtest(args.config)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.optimize_weights:
        result = optimize_weights(args.config, iterations=args.iterations)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    score_futures_probability(args.config)


if __name__ == "__main__":
    main()

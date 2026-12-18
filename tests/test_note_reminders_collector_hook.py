from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

from collector.fetch_snapshots import fetch_snapshots


def test_fetch_snapshots_calls_note_reminders_after_events(tmp_path: Path):
    cfg_path = tmp_path / "config.yaml"
    db_path = tmp_path / "test.db"
    cfg_path.write_text(
        yaml.dump(
            {
                "database": {"path": str(db_path)},
                "collector": {"bootstrap_days": 0},
                "note_reminders": {"enabled": True},
            }
        ),
        encoding="utf-8",
    )

    with patch("collector.fetch_snapshots.sync_token_list", return_value=0), patch(
        "collector.fetch_snapshots.sync_spot_universe", return_value=0
    ), patch(
        "collector.fetch_snapshots.select_tokens_for_collection",
        return_value=([], {"due": 0, "skipped": 0, "total": 0}),
    ), patch(
        "collector.fetch_snapshots.auto_assign_tiers"
    ), patch(
        "collector.fetch_snapshots.graduate_new_alpha_tiers"
    ), patch(
        "collector.fetch_snapshots.refresh_spot_only_tiers"
    ), patch(
        "collector.fetch_snapshots.resolve_all_lifecycle_reasons"
    ), patch(
        "collector.fetch_snapshots.BinanceClient", return_value=MagicMock()
    ), patch(
        "collector.fetch_snapshots.run_event_detection"
    ) as mock_events, patch(
        "collector.fetch_snapshots.score_all_tokens"
    ) as mock_score, patch(
        "collector.note_reminders.run_note_reminders_safe"
    ) as mock_run_reminders, patch(
        "scorer.futures_probability.score_futures_probability"
    ), patch(
        "scorer.backtest_runner.run_daily_backtests", return_value={"ran": []}
    ):
        count = fetch_snapshots(cfg_path, skip_events=False)

    assert count == 0
    mock_events.assert_called_once()
    mock_score.assert_called_once()
    mock_run_reminders.assert_called_once_with(cfg_path)

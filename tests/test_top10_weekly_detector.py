from events.detectors import DetectionContext, detect_top10_weekly_patterns


class _Db:
    def event_exists_recent(self, conn, token_id, event_type, hours=24):
        return False

    def insert_event(self, conn, event):
        self.event = event


def test_weekly_control_uses_last_known_top10_when_latest_is_none():
    snaps = [{"top10_pct": 96.0}, {"top10_pct": 96.2}, {"top10_pct": 96.1}]
    ctx = DetectionContext(
        db=_Db(),
        conn=None,
        token_row={},
        strategy={"top10_min_pct": 95.0, "top10_weekly_drop_alert_pct": 5.0, "top10_stable_volatility_pct": 1.0},
        latest={"top10_pct": None},
        previous={"top10_pct": 96.1},
        week_snaps=snaps,
        symbol="X",
        token_id=1,
    )
    titles = detect_top10_weekly_patterns(ctx)
    assert titles
    assert "96.10%" in titles[0]

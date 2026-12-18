from __future__ import annotations

import pytest

from notes.reminder_parser import (
    KIND_FUTURES_LISTED,
    KIND_METRIC_CHANGE,
    KIND_PRICE,
    KIND_SCHEDULED,
    OP_CHANGE_ABS_GTE,
    OP_CHANGE_LTE,
    parse_note_to_reminder_drafts,
)


def test_parse_price_down():
    drafts = parse_note_to_reminder_drafts("价格跌到 0.145 提醒我买回 25%")
    assert len(drafts) == 1
    d = drafts[0]
    assert d.condition["kind"] == KIND_PRICE
    assert d.condition["operator"] == "lte"
    assert d.condition["threshold"] == pytest.approx(0.145)


def test_parse_price_up():
    drafts = parse_note_to_reminder_drafts("价格涨到 0.22 提醒我卖一半")
    assert len(drafts) == 1
    assert drafts[0].condition["operator"] == "gte"
    assert drafts[0].condition["threshold"] == pytest.approx(0.22)


def test_parse_top10_change_down_with_window():
    drafts = parse_note_to_reminder_drafts("前十占比 2 小时内下降 0.5% 提醒")
    assert len(drafts) == 1
    c = drafts[0].condition
    assert c["kind"] == KIND_METRIC_CHANGE
    assert c["metric"] == "top10_pct"
    assert c["operator"] == OP_CHANGE_LTE
    assert c["threshold"] == pytest.approx(-0.5)
    assert c["window_minutes"] == 120


def test_parse_top10_no_spaces_same_as_example():
    drafts = parse_note_to_reminder_drafts("前十占比2小时内下降0.5%提醒我再看看")
    assert len(drafts) == 1
    c = drafts[0].condition
    assert c["operator"] == OP_CHANGE_LTE
    assert c["threshold"] == pytest.approx(-0.5)
    assert c["window_minutes"] == 120


def test_parse_top10_daily_abs_change():
    drafts = parse_note_to_reminder_drafts(
        "被套一段时间了，不知道该不该放弃，如果单日前十占比变化超过0.5%就得再看看了"
    )
    assert len(drafts) == 1
    c = drafts[0].condition
    assert c["kind"] == KIND_METRIC_CHANGE
    assert c["metric"] == "top10_pct"
    assert c["operator"] == OP_CHANGE_ABS_GTE
    assert c["threshold"] == pytest.approx(0.5)
    assert c["window_minutes"] == 24 * 60


def test_parse_top10_abs_change_window_before_metric():
    drafts = parse_note_to_reminder_drafts("2小时内前十占比变化超过0.5%提醒我看看")
    assert len(drafts) == 1
    c = drafts[0].condition
    assert c["operator"] == OP_CHANGE_ABS_GTE
    assert c["threshold"] == pytest.approx(0.5)
    assert c["window_minutes"] == 120


def test_parse_top10_change_up_short_window_default():
    drafts = parse_note_to_reminder_drafts("前十短时间上升 0.5% 再看看")
    assert len(drafts) == 1
    c = drafts[0].condition
    assert c["operator"] == "change_gte"
    assert c["threshold"] == pytest.approx(0.5)
    assert c["window_minutes"] == 120


def test_parse_holders_change():
    drafts = parse_note_to_reminder_drafts("持币地址 6 小时减少 100 提醒")
    assert len(drafts) == 1
    c = drafts[0].condition
    assert c["metric"] == "holders"
    assert c["operator"] == "change_lte"
    assert c["threshold"] == pytest.approx(-100)
    assert c["window_minutes"] == 360


def test_parse_scheduled_tomorrow_morning():
    drafts = parse_note_to_reminder_drafts("明天早上提醒我复盘 OPG")
    assert len(drafts) == 1
    assert drafts[0].condition["kind"] == KIND_SCHEDULED
    assert drafts[0].trigger_mode == "once"


def test_parse_scheduled_days_later():
    drafts = parse_note_to_reminder_drafts("3 天后再看是否需要加仓")
    assert len(drafts) == 1
    assert drafts[0].condition["kind"] == KIND_SCHEDULED


def test_parse_empty_or_unrecognized():
    assert parse_note_to_reminder_drafts("") == []
    assert parse_note_to_reminder_drafts("   ") == []
    assert parse_note_to_reminder_drafts("只是记录一下想法，没有具体条件") == []


def test_parse_futures_listed_if_then_remind():
    drafts = parse_note_to_reminder_drafts("如果cnpy上合约了，立刻提醒我")
    assert len(drafts) == 1
    d = drafts[0]
    assert d.condition["kind"] == KIND_FUTURES_LISTED
    assert d.trigger_mode == "once"
    assert d.cooldown_hours == 0
    assert d.label == "上合约提醒"


def test_parse_futures_listed_plain_remind():
    drafts = parse_note_to_reminder_drafts("上合约提醒我")
    assert len(drafts) == 1
    assert drafts[0].condition["kind"] == KIND_FUTURES_LISTED


def test_parse_already_listed_price_note_is_not_futures_reminder():
    drafts = parse_note_to_reminder_drafts("已上合约，价格跌到 0.1 提醒我买回")
    assert len(drafts) == 1
    assert drafts[0].condition["kind"] == KIND_PRICE


def test_parse_futures_listed_without_intent_is_ignored():
    assert parse_note_to_reminder_drafts("今天看了一眼上合约进度") == []

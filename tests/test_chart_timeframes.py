from __future__ import annotations

from datetime import timedelta

import pandas as pd
import pytest

from dashboard.chart_timeframes import (
    CHART_BAR_COUNT,
    CHART_TIMEFRAMES,
    DEFAULT_CHART_TIMEFRAME,
    max_history_days,
    normalize_timeframe,
    prepare_chart_dataframe,
    spot_timeframe_caption,
)
from dashboard.charts import (
    HOVER_TIME,
    PANEL_OPEN_INTEREST,
    PANEL_PRICE,
    PANEL_TOP10,
    _apply_hover_spikes,
    _apply_synced_hover,
    build_chart,
    build_spot_only_chart,
    list_available_alpha_panels,
    resolve_visible_panels,
)
from db.timezone import APP_TZ, now_datetime


EXPECTED_TIMEFRAME_KEYS = [
    "1m",
    "5m",
    "15m",
    "30m",
    "2h",
    "4h",
    "12h",
    "1d",
    "1w",
    "1M",
]


def test_chart_timeframes_has_ten_options_in_order():
    assert list(CHART_TIMEFRAMES.keys()) == EXPECTED_TIMEFRAME_KEYS
    assert len(CHART_TIMEFRAMES) == 10


def test_default_timeframe_is_15m():
    assert DEFAULT_CHART_TIMEFRAME == "15m"


def test_normalize_timeframe_falls_back_to_default():
    assert normalize_timeframe("15m") == "15m"
    assert normalize_timeframe("1h") == "15m"
    assert normalize_timeframe("ALL") == "15m"
    assert normalize_timeframe("invalid") == "15m"


def test_max_history_days_covers_one_month_bars():
    one_month_days = CHART_TIMEFRAMES["1M"]["delta"].total_seconds() / 86400 * CHART_BAR_COUNT
    assert max_history_days() >= int(one_month_days)


def test_prepare_chart_dataframe_connects_price_across_funding_only_bar():
    """A 15m bucket with only funding must not punch a hole in the price line."""
    start = now_datetime().replace(minute=0, second=0, microsecond=0)
    rows = [
        {
            "captured_at": start.isoformat(),
            "price": 1.0,
            "top10_pct": 90.0,
            "holders": 100,
        },
        {
            "captured_at": (start + timedelta(minutes=15)).isoformat(),
            "price": None,
            "last_funding_rate": -0.0001,
            "funding_interval_hours": 8,
        },
        {
            "captured_at": (start + timedelta(minutes=30)).isoformat(),
            "price": 1.2,
            "top10_pct": 91.0,
            "holders": 101,
        },
    ]
    out = prepare_chart_dataframe(pd.DataFrame(rows), "15m")
    assert len(out) >= 2
    assert out["price"].isna().sum() == 0
    assert float(out["price"].iloc[0]) == pytest.approx(1.0)
    assert float(out["price"].iloc[1]) == pytest.approx(1.0)


def test_prepare_chart_dataframe_ffills_top10_and_holders_across_price_only_bars():
    start = now_datetime().replace(minute=0, second=0, microsecond=0)
    rows = [
        {
            "captured_at": start.isoformat(),
            "price": 1.0,
            "top10_pct": 90.0,
            "holders": 100,
        },
        {
            "captured_at": (start + timedelta(minutes=15)).isoformat(),
            "price": 1.1,
            "top10_pct": None,
            "holders": None,
        },
        {
            "captured_at": (start + timedelta(minutes=30)).isoformat(),
            "price": 1.2,
            "top10_pct": 91.0,
            "holders": 110,
        },
    ]
    out = prepare_chart_dataframe(pd.DataFrame(rows), "15m")
    assert out["top10_pct"].isna().sum() == 0
    assert out["holders"].isna().sum() == 0
    assert float(out["top10_pct"].iloc[1]) == pytest.approx(90.0)
    assert float(out["holders"].iloc[1]) == pytest.approx(100)


def test_prepare_chart_dataframe_ffills_open_interest_across_price_only_bars():
    start = now_datetime().replace(minute=0, second=0, microsecond=0)
    rows = [
        {
            "captured_at": start.isoformat(),
            "price": 1.0,
            "futures_open_interest": 120000.0,
        },
        {
            "captured_at": (start + timedelta(minutes=15)).isoformat(),
            "price": 1.1,
            "futures_open_interest": None,
        },
        {
            "captured_at": (start + timedelta(minutes=30)).isoformat(),
            "price": 1.2,
            "futures_open_interest": 130000.0,
        },
    ]
    out = prepare_chart_dataframe(pd.DataFrame(rows), "15m")
    assert out["futures_open_interest"].isna().sum() == 0
    assert float(out["futures_open_interest"].iloc[1]) == pytest.approx(120000.0)


def test_prepare_chart_dataframe_resamples_to_15m():
    now = now_datetime()
    rows = []
    for i in range(120):
        ts = (now - timedelta(minutes=i * 5)).replace(microsecond=0).isoformat()
        rows.append(
            {
                "captured_at": ts,
                "price": 1.0 + i * 0.01,
                "top10_pct": 90.0,
                "holders": 1000 + i,
            }
        )
    df = pd.DataFrame(rows)
    out = prepare_chart_dataframe(df, "15m")
    assert not out.empty
    assert len(out) <= CHART_BAR_COUNT
    assert out["price"].notna().any()


def test_spot_timeframe_caption_warns_on_fine_intervals():
    fine = spot_timeframe_caption("15m")
    coarse = spot_timeframe_caption("4h")
    assert "1h" in fine
    assert "插值" in fine
    assert "插值" not in coarse


def test_build_chart_connects_top10_and_holders_across_price_only_gap():
    now = now_datetime()
    history = []
    for i in range(8):
        ts = (now - timedelta(minutes=(7 - i) * 15)).replace(microsecond=0).isoformat()
        history.append(
            {
                "captured_at": ts,
                "price": 1.0 + i * 0.01,
                "top10_pct": 90.0 if i in (0, 7) else None,
                "holders": 1000 if i in (0, 7) else None,
            }
        )
    fig = build_chart(history, {"top10_min_pct": 95.0}, time_range="15m", has_futures=False)
    traces = {trace.name: trace for trace in fig.data}
    top10 = traces["前十占比 (%)"]
    holders = traces["持币地址数"]
    assert top10.connectgaps is True
    assert holders.connectgaps is True
    assert all(y is not None and not (isinstance(y, float) and pd.isna(y)) for y in top10.y)
    assert all(y is not None and not (isinstance(y, float) and pd.isna(y)) for y in holders.y)
    assert len(list(top10.y)) >= 8
    assert len(list(holders.y)) >= 8
    assert float(top10.y[1]) == pytest.approx(90.0)
    assert float(holders.y[1]) == pytest.approx(1000)


def test_apply_synced_hover_enables_spike_lines():
    history = []
    now = now_datetime()
    for i in range(5):
        history.append(
            {
                "captured_at": (now - timedelta(hours=i)).replace(microsecond=0).isoformat(),
                "price": 1.0,
                "top10_pct": 90.0,
                "holders": 100,
            }
        )
    fig = build_chart(history, {"top10_min_pct": 95.0}, time_range="4h", has_futures=False)
    assert fig.layout.hovermode == "x"
    assert fig.layout.hoversubplots == "axis"
    assert all(trace.xaxis == "x" for trace in fig.data)
    assert fig.layout.xaxis.showspikes is True
    assert fig.layout.xaxis.spikemode == "across"
    assert fig.layout.xaxis.spikedash == "dash"


def test_apply_synced_hover_on_empty_figure():
    import plotly.graph_objects as go

    fig = go.Figure()
    _apply_hover_spikes(fig)
    assert fig.layout.hovermode == "x"
    assert fig.layout.hoversubplots == "axis"
    assert fig.layout.xaxis.showspikes is True


def test_build_spot_only_chart_price_not_collapsed_to_vertical_line():
    now = now_datetime().replace(minute=0, second=0, microsecond=0)
    history = []
    for i in range(24):
        ts = (now - timedelta(hours=23 - i)).isoformat()
        history.append(
            {
                "captured_at": ts,
                "price": 1.0 + i * 0.01,
                "volume_24h": 1000.0 + i,
            }
        )
    fig = build_spot_only_chart(history, time_range="1h")
    price_trace = next(t for t in fig.data if t.name == "Spot 价格")
    x_values = list(price_trace.x)
    assert len(set(x_values)) >= 20
    x_min = pd.to_datetime(min(x_values))
    x_max = pd.to_datetime(max(x_values))
    assert (x_max - x_min).total_seconds() >= 3 * 3600
    assert price_trace.xaxis in (None, "x", "x1")
    assert price_trace.xaxis != "x2"


def _right_edge_value_annotations(fig):
    subplot_titles = {
        "价格 (USD)",
        "前十占比 (%)",
        "持币地址数",
        "持仓结构 (%)",
        "合约费率 (%)",
        "未平仓合约总价值",
        "持仓量多空比",
        "资费间隔 (小时)",
    }
    hline_labels = {"95.0%", "99%", "1.0 中性"}
    labels = []
    for ann in fig.layout.annotations:
        text = str(getattr(ann, "text", "") or "")
        if not text or text in subplot_titles or text in hline_labels:
            continue
        if ann.xref == "paper" and ann.yref == "paper":
            labels.append(ann)
    return labels


def test_right_edge_latest_values_use_paper_coordinates():
    now = now_datetime()
    history = [
        {
            "captured_at": (now - timedelta(hours=i)).replace(microsecond=0).isoformat(),
            "price": 0.1714,
            "top10_pct": 87.85,
            "holders": 46533,
            "funding_rate": 0.00005,
            "last_funding_rate": 0.00005,
            "funding_interval_hours": 8,
        }
        for i in range(10)
    ]
    fig = build_chart(history, {"top10_min_pct": 95.0}, time_range="4h", has_futures=True)
    assert all(trace.xaxis == "x" for trace in fig.data)

    x0 = str(fig.data[0].x[0])
    assert x0.startswith("2026") or "2025" in x0

    labels = _right_edge_value_annotations(fig)
    assert len(labels) >= 5
    by_text = {str(ann.text): ann for ann in labels}
    assert "87.85%" in by_text
    top10_ann = by_text["87.85%"]
    assert top10_ann.xref == "paper"
    assert top10_ann.yref == "paper"
    assert top10_ann.x == 0.995
    assert 0 < top10_ann.y < 1
    assert top10_ann.xanchor == "right"
    assert top10_ann.font.color == "#dc2626"


def test_subplot_titles_sit_inside_their_own_panels():
    now = now_datetime()
    history = [
        {
            "captured_at": (now - timedelta(hours=11 - i)).replace(microsecond=0).isoformat(),
            "price": 0.12 + i * 0.001,
            "top10_pct": 90.0,
            "holders": 1000 + i,
            "smart_money_pct": 1.0 + i * 0.02,
            "kol_pct": 0.5,
            "dev_pct": 2.0,
            "pro_pct": 0.2,
            "funding_rate": 0.00005,
            "last_funding_rate": 0.00005,
            "funding_interval_hours": 8,
            "futures_open_interest": 100000 + i * 5000,
            "futures_ls_position_ratio": 1.1 + i * 0.02,
        }
        for i in range(12)
    ]
    fig = build_chart(history, {"top10_min_pct": 95.0}, time_range="1h", has_futures=True)
    titles = {
        str(ann.text): ann
        for ann in fig.layout.annotations
        if str(getattr(ann, "text", "") or "")
        in {"持仓结构 (%)", "合约费率 (%)", "未平仓合约总价值", "持仓量多空比", "持币地址数", "资费间隔 (小时)"}
    }
    assert "持仓结构 (%)" in titles
    assert "合约费率 (%)" in titles
    assert "未平仓合约总价值" in titles
    assert "持仓量多空比" in titles
    cohort_domain = fig.layout.yaxis4.domain
    funding_domain = fig.layout.yaxis5.domain
    oi_domain = fig.layout.yaxis6.domain
    position_domain = fig.layout.yaxis7.domain
    cohort_title_y = float(titles["持仓结构 (%)"].y)
    funding_title_y = float(titles["合约费率 (%)"].y)
    oi_title_y = float(titles["未平仓合约总价值"].y)
    position_title_y = float(titles["持仓量多空比"].y)
    assert cohort_domain[0] <= cohort_title_y <= cohort_domain[1]
    assert funding_domain[0] <= funding_title_y <= funding_domain[1]
    assert oi_domain[0] <= oi_title_y <= oi_domain[1]
    assert position_domain[0] <= position_title_y <= position_domain[1]
    assert cohort_title_y > funding_title_y
    assert funding_title_y > oi_title_y > position_title_y


def test_open_interest_uses_compact_usd_like_market_cap():
    fig = build_chart(_full_futures_history(), {"top10_min_pct": 95.0}, time_range="1h", has_futures=True)
    oi = next(trace for trace in fig.data if trace.name == "未平仓合约总价值")
    assert list(oi.customdata)[0] == "$100K"
    assert "$125K" in {str(ann.text) for ann in _right_edge_value_annotations(fig)}
    assert fig.layout.yaxis5.exponentformat == "SI"


def test_build_chart_adds_open_interest_and_position_ratio_panels():
    now = now_datetime().replace(minute=0, second=0, microsecond=0)
    history = [
        {
            "captured_at": (now - timedelta(hours=5 - i)).isoformat(),
            "price": 1.0 + i * 0.02,
            "top10_pct": 90.0 + i * 0.1,
            "holders": 1000 + i,
            "funding_rate": 0.0001,
            "last_funding_rate": 0.0002,
            "funding_interval_hours": 8,
            "futures_open_interest": 100000 + i * 5000,
            "futures_ls_account_ratio": 9.999,
            "futures_ls_position_ratio": 1.1 + i * 0.05,
        }
        for i in range(6)
    ]
    fig = build_chart(history, {"top10_min_pct": 95.0}, time_range="1h", has_futures=True)
    traces = {trace.name: trace for trace in fig.data}
    assert "未平仓合约总价值" in traces
    assert "持仓量多空比" in traces
    assert "人数多空比" not in traces
    assert list(traces["持仓量多空比"].y)[0] != pytest.approx(9.999)


def test_build_spot_only_chart_adds_open_interest_panel():
    now = now_datetime().replace(minute=0, second=0, microsecond=0)
    history = [
        {
            "captured_at": (now - timedelta(hours=5 - i)).isoformat(),
            "price": 1.0 + i * 0.01,
            "volume_24h": 1000 + i * 10,
        }
        for i in range(6)
    ]
    futures_history = [
        {
            "captured_at": (now - timedelta(hours=5 - i)).isoformat(),
            "funding_rate": 0.0001,
            "last_funding_rate": 0.0002,
            "futures_open_interest": 200000 + i * 10000,
            "futures_ls_position_ratio": 1.2 + i * 0.03,
        }
        for i in range(6)
    ]
    fig = build_spot_only_chart(history, futures_history=futures_history, has_futures=True, time_range="1h")
    traces = {trace.name: trace for trace in fig.data}
    assert "未平仓合约总价值" in traces
    assert "持仓量多空比" in traces


def _annotation_texts(fig) -> set[str]:
    return {str(getattr(ann, "text", "") or "") for ann in fig.layout.annotations}


def _yaxis_keys(fig) -> list[str]:
    keys = []
    for key in fig.layout:
        if key == "yaxis" or (key.startswith("yaxis") and key[5:].isdigit()):
            keys.append(key)
    return keys


def _full_futures_history(*, include_account_ratio: bool = False) -> list[dict]:
    now = now_datetime().replace(minute=0, second=0, microsecond=0)
    history = []
    for i in range(6):
        row = {
            "captured_at": (now - timedelta(hours=5 - i)).isoformat(),
            "price": 1.0 + i * 0.02,
            "top10_pct": 90.0 + i * 0.1,
            "holders": 1000 + i,
            "funding_rate": 0.0001,
            "last_funding_rate": 0.0002,
            "funding_interval_hours": 8,
            "futures_open_interest": 100000 + i * 5000,
            "futures_ls_position_ratio": 1.1 + i * 0.05,
        }
        if include_account_ratio:
            row["futures_ls_account_ratio"] = 9.999
        history.append(row)
    return history


def test_resolve_visible_panels_keeps_available_order():
    available = [PANEL_PRICE, PANEL_TOP10, PANEL_OPEN_INTEREST]
    assert resolve_visible_panels(available, None) == available
    assert resolve_visible_panels(available, {PANEL_TOP10, PANEL_PRICE}) == [PANEL_PRICE, PANEL_TOP10]


def test_list_available_alpha_panels_matches_data():
    panels = list_available_alpha_panels(_full_futures_history(), time_range="1h", has_futures=True)
    assert panels == [
        PANEL_PRICE,
        PANEL_TOP10,
        "holders",
        "funding",
        PANEL_OPEN_INTEREST,
        "position_ratio",
        "funding_interval",
    ]


def test_build_chart_defaults_to_all_available_panels():
    fig = build_chart(_full_futures_history(), {"top10_min_pct": 95.0}, time_range="1h", has_futures=True)
    traces = {trace.name for trace in fig.data}
    assert "价格 (USD)" in traces
    assert "未平仓合约总价值" in traces
    assert "持仓量多空比" in traces
    assert "资费间隔" in traces
    assert len(_yaxis_keys(fig)) == 7


def test_build_chart_visible_panels_price_and_top10_only():
    fig = build_chart(
        _full_futures_history(),
        {"top10_min_pct": 95.0},
        time_range="1h",
        has_futures=True,
        visible_panels={PANEL_PRICE, PANEL_TOP10},
    )
    traces = {trace.name for trace in fig.data}
    titles = _annotation_texts(fig)
    assert traces == {"价格 (USD)", "前十占比 (%)"}
    assert "持币地址数" not in titles
    assert "未平仓合约总价值" not in titles
    assert "持仓量多空比" not in titles
    assert "合约费率 (%)" not in titles
    assert len(_yaxis_keys(fig)) == 2


def test_build_chart_hides_open_interest_axis_when_panel_unchecked():
    history = _full_futures_history()
    visible = [
        panel
        for panel in list_available_alpha_panels(history, time_range="1h", has_futures=True)
        if panel != PANEL_OPEN_INTEREST
    ]
    fig = build_chart(
        history,
        {"top10_min_pct": 95.0},
        time_range="1h",
        has_futures=True,
        visible_panels=visible,
    )
    traces = {trace.name for trace in fig.data}
    titles = _annotation_texts(fig)
    assert "未平仓合约总价值" not in traces
    assert "未平仓合约总价值" not in titles
    assert "持仓量多空比" in traces
    assert len(_yaxis_keys(fig)) == 6


def test_build_chart_hover_templates_include_time():
    history = _full_futures_history()
    for row in history:
        row["smart_money_pct"] = 1.2
        row["kol_pct"] = 0.4
    fig = build_chart(history, {"top10_min_pct": 95.0}, time_range="1h", has_futures=True)
    assert fig.data
    for trace in fig.data:
        assert HOVER_TIME in str(trace.hovertemplate)


def test_build_spot_only_chart_hover_templates_include_time():
    now = now_datetime().replace(minute=0, second=0, microsecond=0)
    history = [
        {
            "captured_at": (now - timedelta(hours=5 - i)).isoformat(),
            "price": 1.0 + i * 0.01,
            "volume_24h": 1000 + i * 10,
        }
        for i in range(6)
    ]
    futures_history = [
        {
            "captured_at": (now - timedelta(hours=5 - i)).isoformat(),
            "funding_rate": 0.0001,
            "last_funding_rate": 0.0002,
            "futures_open_interest": 200000 + i * 10000,
            "futures_ls_position_ratio": 1.2 + i * 0.03,
        }
        for i in range(6)
    ]
    fig = build_spot_only_chart(
        history,
        futures_history=futures_history,
        has_futures=True,
        time_range="1h",
    )
    assert fig.data
    for trace in fig.data:
        assert HOVER_TIME in str(trace.hovertemplate)


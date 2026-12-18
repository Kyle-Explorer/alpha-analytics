from __future__ import annotations

import pandas as pd

from dashboard.analysis_navigation import (
    ANALYSIS_JUMP_SYMBOL_PARAM,
    ANALYSIS_JUMP_TOKEN_PARAM,
    build_analysis_jump_url,
    parse_analysis_jump_params,
)
from dashboard.field_registry import enum_fields_for
from dashboard.labels_util import apply_funding_rate_columns, format_significant, load_labels, translate_dataframe
from dashboard.table_views import (
    ROW_ANALYSIS_TABLE_CSS,
    _build_column_config,
    build_row_analysis_table_document,
    build_row_analysis_table_html,
)


def test_build_analysis_jump_url() -> None:
    assert build_analysis_jump_url(42, "BTC") == f"?{ANALYSIS_JUMP_TOKEN_PARAM}=42&{ANALYSIS_JUMP_SYMBOL_PARAM}=BTC"
    assert (
        build_analysis_jump_url(7, "A/B")
        == f"?{ANALYSIS_JUMP_TOKEN_PARAM}=7&{ANALYSIS_JUMP_SYMBOL_PARAM}=A%2FB"
    )


def test_parse_analysis_jump_params_success() -> None:
    assert parse_analysis_jump_params({"aa_token": "42", "s": "BTC"}) == (42, "BTC")
    assert parse_analysis_jump_params({"aa_token": ["99"], "s": ["ETH"]}) == (99, "ETH")


def test_parse_analysis_jump_params_invalid() -> None:
    assert parse_analysis_jump_params({}) is None
    assert parse_analysis_jump_params({"aa_token": "42"}) is None
    assert parse_analysis_jump_params({"s": "BTC"}) is None
    assert parse_analysis_jump_params({"aa_token": "abc", "s": "BTC"}) is None


def test_format_significant() -> None:
    assert format_significant(0) == "0"
    assert format_significant(None) == "—"
    assert format_significant(0.000123456789) == "0.00012346"
    assert format_significant(67234.567) == "67235"
    assert format_significant(123.456789) == "123.46"


def test_build_row_analysis_table_html_structure_and_formatting() -> None:
    labels = load_labels()
    lookup = pd.DataFrame(
        [{"token_id": 10, "symbol": "BTC", "market_cap": 39_250_000.0}]
    )
    cols = ["symbol", "market_cap"]
    subset = lookup[cols].copy()
    display = subset.copy()
    final = translate_dataframe(display, labels, enum_fields_for(cols))

    html = build_row_analysis_table_html(lookup, subset, display, final, cols, labels)
    symbol_label = labels["columns"]["symbol"]

    assert "aa-action-col" in html
    assert "aa-data-col" in html
    assert 'href="?aa_token=10&amp;s=BTC"' in html
    assert ">分析</a>" in html
    assert "$39.25M" in html
    assert symbol_label in html
    assert html.index("aa-action-col") < html.index(symbol_label)
    assert "data-sort-value=\"39250000.0\"" in html or 'data-sort-value="39250000"' in html


def test_build_row_analysis_table_html_price_sig5() -> None:
    labels = load_labels()
    price_val = 0.000123456789
    lookup = pd.DataFrame([{"token_id": 10, "symbol": "BTC", "price": price_val}])
    cols = ["symbol", "price"]
    subset = lookup[cols].copy()
    display = subset.copy()
    final = translate_dataframe(display, labels, enum_fields_for(cols))

    html = build_row_analysis_table_html(lookup, subset, display, final, cols, labels)
    assert format_significant(price_val) in html
    assert f">{format_significant(price_val)}</td>" in html
    assert f'data-sort-value="{price_val}"' in html


def test_row_analysis_table_header_wrap_css() -> None:
    css = ROW_ANALYSIS_TABLE_CSS
    assert "aa-header-text" in css
    assert "-webkit-line-clamp: 2" in css
    assert "white-space: normal" in css
    assert "thead th.aa-data-col" in css
    assert "white-space: nowrap" not in css.split("thead th.aa-data-col")[1].split("}")[0]


def test_build_row_analysis_table_document_includes_css_and_sort_js() -> None:
    labels = load_labels()
    lookup = pd.DataFrame([{"token_id": 10, "symbol": "BTC", "market_cap": 1_000_000.0}])
    cols = ["symbol", "market_cap"]
    subset = lookup[cols]
    display = subset.copy()
    final = translate_dataframe(display, labels, enum_fields_for(cols))

    doc = build_row_analysis_table_document(lookup, subset, display, final, cols, labels)
    assert ROW_ANALYSIS_TABLE_CSS.strip() in doc
    assert "aa-row-table" in doc
    assert "initRowAnalysisTables" in doc
    assert "border: 1px solid #4a4a4a" in doc


def test_build_column_config_compact_usd_for_market_cap() -> None:
    labels = load_labels()
    df = pd.DataFrame({"market_cap": [39_250_000.0], "fdv": [50_000_000.0]})
    config = _build_column_config(df, labels)
    market_cap_label = labels["columns"]["market_cap"]
    fdv_label = labels["columns"]["fdv"]
    assert market_cap_label in config
    assert fdv_label in config
    assert config[market_cap_label]["type_config"]["format"] == "compact"
    assert config[fdv_label]["type_config"]["format"] == "compact"


def test_build_column_config_sig5_for_price() -> None:
    labels = load_labels()
    df = pd.DataFrame({"price": [0.000123456789]})
    config = _build_column_config(df, labels)
    price_label = labels["columns"]["price"]
    assert price_label in config
    assert config[price_label]["type_config"]["format"] == "%.5g"

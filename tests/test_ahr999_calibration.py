from __future__ import annotations

import pytest

from collector.ahr999_calibration import _extract_ahr999_from_html


def test_extract_ahr999_from_html_json_blob():
    html = '{"ahr999": 0.367, "other": 1}'
    assert _extract_ahr999_from_html(html) == pytest.approx(0.367)


def test_extract_ahr999_from_html_missing():
    assert _extract_ahr999_from_html("<html></html>") is None

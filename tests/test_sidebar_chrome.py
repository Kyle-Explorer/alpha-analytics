from __future__ import annotations

from dashboard.sidebar_chrome import (
    _SIDEBAR_CHROME_JS,
    _build_sidebar_chrome_css,
    nav_theme_contrast,
    nav_theme_tokens,
)


def test_nav_theme_tokens_dark():
    tokens = nav_theme_tokens("dark")
    assert tokens["--aa-nav-bg"] == "#0e1117"
    assert tokens["--aa-nav-text"] == "#fafafa"


def test_nav_theme_tokens_light():
    tokens = nav_theme_tokens("light")
    assert tokens["--aa-nav-bg"] == "#ffffff"
    assert tokens["--aa-nav-text"] == "#31333f"


def test_nav_theme_tokens_defaults_to_dark():
    tokens = nav_theme_tokens(None)
    assert tokens["--aa-nav-bg"] == "#0e1117"


def test_nav_theme_contrast_is_strong():
    for theme in ("dark", "light"):
        tokens = nav_theme_tokens(theme)
        assert nav_theme_contrast(tokens) >= 0.45


def test_build_sidebar_css_injects_theme_vars():
    css = _build_sidebar_chrome_css(nav_theme_tokens("dark"))
    assert "--aa-nav-bg: #0e1117;" in css
    assert "--aa-nav-text: #fafafa;" in css
    assert "color: var(--aa-nav-text) !important;" in css


def test_sidebar_js_uses_fast_non_resetting_collapse():
    assert "const FLYOUT_VERSION = 10;" in _SIDEBAR_CHROME_JS
    assert "const LEAVE_MS = 80;" in _SIDEBAR_CHROME_JS
    assert "if (leaveTimer) {" in _SIDEBAR_CHROME_JS
    assert "return;" in _SIDEBAR_CHROME_JS
    assert 'addEventListener("mouseleave", scheduleCollapse' in _SIDEBAR_CHROME_JS

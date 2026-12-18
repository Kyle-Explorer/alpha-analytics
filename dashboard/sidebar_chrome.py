"""Edge-triggered hover flyout sidebar chrome."""

from __future__ import annotations

import streamlit as st

_NAV_THEME_DARK = {"--aa-nav-bg": "#0e1117", "--aa-nav-text": "#fafafa"}
_NAV_THEME_LIGHT = {"--aa-nav-bg": "#ffffff", "--aa-nav-text": "#31333f"}

_SIDEBAR_CHROME_CSS_BASE = """
[data-testid="stExpandSidebarButton"],
[data-testid="stSidebarCollapseButton"] {
    position: fixed !important;
    width: 1px !important;
    height: 1px !important;
    opacity: 0 !important;
    overflow: hidden !important;
    pointer-events: none !important;
}

[data-testid="stAppViewContainer"],
[data-testid="stMain"],
section.main {
    margin-left: 0 !important;
    width: 100% !important;
    max-width: 100% !important;
}

[data-testid="stMainBlockContainer"],
.main .block-container {
    padding-left: 2rem !important;
    padding-right: 1.25rem !important;
}

section[data-testid="stSidebar"] {
    position: fixed !important;
    top: 0.75rem !important;
    left: 0.75rem !important;
    bottom: 0.75rem !important;
    height: auto !important;
    min-height: calc(100vh - 1.5rem) !important;
    max-height: calc(100vh - 1.5rem) !important;
    width: min(17.5rem, calc(100vw - 1.5rem)) !important;
    min-width: min(17.5rem, calc(100vw - 1.5rem)) !important;
    max-width: min(17.5rem, calc(100vw - 1.5rem)) !important;
    margin: 0 !important;
    z-index: 999990 !important;
    border: none !important;
    border-radius: 18px !important;
    background: var(--aa-nav-panel-bg) !important;
    box-shadow: 0 18px 48px var(--aa-nav-shadow) !important;
    overflow: hidden !important;
    transform: translateX(calc(-100% - 1rem)) !important;
    opacity: 0 !important;
    pointer-events: none !important;
    visibility: hidden !important;
    color: var(--aa-nav-text) !important;
    color-scheme: inherit !important;
    transition: opacity 160ms ease, transform 160ms ease, visibility 160ms ease !important;
}

section[data-testid="stSidebar"].aa-nav-open {
    transform: translateX(0) !important;
    opacity: 1 !important;
    pointer-events: auto !important;
    visibility: visible !important;
    background: var(--aa-nav-panel-bg) !important;
    color: var(--aa-nav-text) !important;
}

section[data-testid="stSidebar"] > div,
section[data-testid="stSidebar"] [data-testid="stSidebarContent"],
section[data-testid="stSidebar"] [data-testid="stSidebarUserContent"],
section[data-testid="stSidebar"] [data-testid="stVerticalBlock"],
section[data-testid="stSidebar"] [data-testid="stVerticalBlockBorderWrapper"] {
    background: var(--aa-nav-panel-bg) !important;
    color: var(--aa-nav-text) !important;
}

[data-testid="stSidebarContent"] {
    padding-top: 0.35rem !important;
    padding-bottom: 0.75rem !important;
}

[data-testid="stSidebarUserContent"] {
    display: flex !important;
    flex-direction: column !important;
    min-height: calc(100vh - 2.5rem) !important;
}

.aa-nav-edge-hint {
    position: fixed;
    top: 0;
    left: 0;
    width: 10px;
    height: 100vh;
    z-index: 999989;
    pointer-events: none;
    background: linear-gradient(
        90deg,
        var(--aa-nav-edge) 0%,
        transparent 100%
    );
    opacity: 0.55;
}

.aa-nav-brand {
    font-size: 0.78rem;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--aa-nav-muted) !important;
    padding: 0.15rem 0.35rem 0.85rem;
}

.aa-nav-group-label {
    font-size: 0.72rem;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--aa-nav-muted) !important;
    padding: 0.55rem 0.35rem 0.35rem;
}

.aa-nav-item {
    display: block;
    padding: 0.62rem 0.75rem;
    margin: 0.12rem 0;
    border-radius: 10px;
    font-size: 0.94rem;
    font-weight: 500;
    line-height: 1.25;
    color: var(--aa-nav-text) !important;
}

.aa-nav-item.aa-nav-active {
    background: var(--aa-nav-active);
    font-weight: 600;
    color: var(--aa-nav-text) !important;
}

.aa-nav-spacer {
    flex: 1 1 auto;
    min-height: 1.5rem;
}

[data-testid="stSidebar"] [data-testid="stVerticalBlock"] > div:has(.aa-nav-spacer) {
    margin-top: auto !important;
}

[data-testid="stSidebar"] div[class*="st-key-nav_"] button,
[data-testid="stSidebar"] div[class*="st-key-nav_"] button p {
    width: 100% !important;
    justify-content: flex-start !important;
    text-align: left !important;
    border: none !important;
    box-shadow: none !important;
    background: transparent !important;
    color: var(--aa-nav-text) !important;
    font-size: 0.94rem !important;
    font-weight: 500 !important;
    padding: 0.62rem 0.75rem !important;
    min-height: 0 !important;
    border-radius: 10px !important;
}

[data-testid="stSidebar"] div[class*="st-key-nav_"] button:hover {
    background: var(--aa-nav-hover) !important;
    color: var(--aa-nav-text) !important;
    border: none !important;
}

[data-testid="stSidebar"] div[class*="st-key-nav_"] {
    margin: 0.12rem 0 !important;
}

[data-testid="stSidebar"] div[class*="st-key-nav_"] button:focus {
    box-shadow: none !important;
    outline: none !important;
}

[data-testid="stSidebar"] .stCheckbox label span {
    font-size: 0.88rem !important;
    color: var(--aa-nav-text) !important;
}

[data-testid="stSidebar"] hr,
[data-testid="stSidebar"] [data-testid="stHeader"],
[data-testid="stSidebar"] [data-testid="stSidebarHeader"] {
    display: none !important;
}
"""

_SIDEBAR_CHROME_JS = """
<div style="display:none!important;height:0!important;overflow:hidden!important" aria-hidden="true">
<script>
(function () {
    const win = window.parent || window;
    const doc = win.document;
    const FLYOUT_VERSION = 10;
    if (doc.__aaNavFlyoutVersion === FLYOUT_VERSION) {
        return;
    }
    doc.__aaNavFlyoutVersion = FLYOUT_VERSION;

    const EDGE_PX = 12;
    const LEAVE_MS = 80;
    let leaveTimer = null;
    let open = false;

    function sidebarEl() {
        return doc.querySelector('[data-testid="stSidebar"]');
    }

    function setOpen(next) {
        open = Boolean(next);
        const sidebar = sidebarEl();
        if (sidebar) {
            sidebar.classList.toggle("aa-nav-open", open);
        }
    }

    function ensureEdgeHint() {
        if (doc.getElementById("aa-nav-edge-hint")) {
            return;
        }
        const hint = doc.createElement("div");
        hint.id = "aa-nav-edge-hint";
        hint.className = "aa-nav-edge-hint";
        doc.body.appendChild(hint);
    }

    function cancelCollapse() {
        if (leaveTimer) {
            clearTimeout(leaveTimer);
            leaveTimer = null;
        }
    }

    function collapseSidebar() {
        cancelCollapse();
        setOpen(false);
    }

    function scheduleCollapse() {
        if (leaveTimer) {
            return;
        }
        leaveTimer = setTimeout(function () {
            leaveTimer = null;
            collapseSidebar();
        }, LEAVE_MS);
    }

    function expandSidebar() {
        cancelCollapse();
        setOpen(true);
        bindSidebarHover();
    }

    function pointerInsideSidebar(event) {
        const sidebar = sidebarEl();
        if (!sidebar || !open) {
            return false;
        }
        const rect = sidebar.getBoundingClientRect();
        return (
            event.clientX >= rect.left &&
            event.clientX <= rect.right &&
            event.clientY >= rect.top &&
            event.clientY <= rect.bottom
        );
    }

    function bindSidebarHover() {
        const sidebar = sidebarEl();
        if (!sidebar || sidebar.__aaNavHoverBound) {
            return;
        }
        sidebar.__aaNavHoverBound = true;
        sidebar.addEventListener("mouseenter", cancelCollapse, { passive: true });
        sidebar.addEventListener("mouseleave", scheduleCollapse, { passive: true });
    }

    ensureEdgeHint();
    bindSidebarHover();

    doc.addEventListener(
        "mousemove",
        function (event) {
            if (event.clientX <= EDGE_PX) {
                expandSidebar();
                return;
            }
            if (!open) {
                return;
            }
            if (pointerInsideSidebar(event)) {
                cancelCollapse();
                return;
            }
            scheduleCollapse();
        },
        { passive: true }
    );

    doc.addEventListener("mousedown", function (event) {
        if (!open) {
            return;
        }
        if (pointerInsideSidebar(event)) {
            return;
        }
        collapseSidebar();
    });
})();
</script>
</div>
"""


def nav_theme_tokens(theme_type: str | None) -> dict[str, str]:
    """Return opaque sidebar CSS variables for the given Streamlit theme type."""
    if theme_type == "light":
        return dict(_NAV_THEME_LIGHT)
    return dict(_NAV_THEME_DARK)


def nav_theme_contrast(tokens: dict[str, str]) -> float:
    """Relative luminance gap between nav background and text (for tests)."""

    def _luminance(hex_color: str) -> float:
        h = hex_color.lstrip("#")
        r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

        def _channel(c: float) -> float:
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

        r, g, b = (_channel(r), _channel(g), _channel(b))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    bg = _luminance(tokens["--aa-nav-bg"])
    text = _luminance(tokens["--aa-nav-text"])
    return abs(bg - text)


def _build_sidebar_chrome_css(tokens: dict[str, str]) -> str:
    root_vars = "\n".join(f"    {key}: {value};" for key, value in tokens.items())
    return f"""
<style>
:root {{
{root_vars}
    --aa-nav-panel-bg: var(--aa-nav-bg);
    --aa-nav-muted: color-mix(in srgb, var(--aa-nav-text) 52%, transparent);
    --aa-nav-hover: color-mix(in srgb, var(--aa-nav-text) 7%, transparent);
    --aa-nav-active: color-mix(in srgb, var(--aa-nav-text) 11%, transparent);
    --aa-nav-edge: color-mix(in srgb, var(--aa-nav-text) 16%, transparent);
    --aa-nav-shadow: color-mix(in srgb, #000 40%, transparent);
}}
{_SIDEBAR_CHROME_CSS_BASE}
</style>
"""


def _current_theme_type() -> str | None:
    try:
        return st.context.theme.type
    except Exception:
        return None


def inject_sidebar_chrome() -> None:
    """Inject hover flyout sidebar styling and edge-triggered open/close behavior."""
    tokens = nav_theme_tokens(_current_theme_type())
    st.markdown(_build_sidebar_chrome_css(tokens), unsafe_allow_html=True)
    st.html(_SIDEBAR_CHROME_JS, unsafe_allow_javascript=True)

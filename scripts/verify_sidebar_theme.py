#!/usr/bin/env python3
"""Browser smoke test: sidebar has dark opaque bg + light text when app is dark."""

from __future__ import annotations

import re
import sys


def _parse_rgb(color: str) -> tuple[float, float, float]:
    m = re.match(
        r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)",
        color.strip(),
    )
    if not m:
        raise ValueError(f"unsupported color: {color!r}")
    return float(m.group(1)), float(m.group(2)), float(m.group(3))


def _luminance(rgb: tuple[float, float, float]) -> float:
    def channel(c: float) -> float:
        c /= 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _check_styles(styles: dict, *, label: str) -> None:
    bg_rgb = _parse_rgb(styles["bg"])
    text_rgb = _parse_rgb(styles["color"])
    bg_l = _luminance(bg_rgb)
    text_l = _luminance(text_rgb)
    contrast = abs(bg_l - text_l)

    print(f"[{label}] styles:", styles)
    print(f"[{label}] contrast={contrast:.3f}")

    if bg_l > 0.7 and text_l > 0.7:
        raise AssertionError(f"{label}: near-white background AND near-white text")
    if contrast < 0.45:
        raise AssertionError(f"{label}: insufficient sidebar contrast")


def main() -> int:
    from playwright.sync_api import sync_playwright

    url = "http://127.0.0.1:8501/"
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        for label, dark in (("light", False), ("dark", True)):
            page = browser.new_page()
            if dark:
                page.emulate_media(color_scheme="dark")
            page.goto(url, wait_until="networkidle", timeout=60000)
            page.wait_for_selector('[data-testid="stSidebar"]', state="attached", timeout=60000)
            page.evaluate(
                """() => {
                    const sidebar = document.querySelector('[data-testid="stSidebar"]');
                    if (sidebar) sidebar.classList.add('aa-nav-open');
                }"""
            )
            styles = page.evaluate(
                """() => {
                    const sidebar = document.querySelector('[data-testid="stSidebar"]');
                    const cs = window.getComputedStyle(sidebar);
                    const root = window.getComputedStyle(document.documentElement);
                    return {
                        bg: cs.backgroundColor,
                        color: cs.color,
                        navBgVar: root.getPropertyValue('--aa-nav-bg').trim(),
                        navTextVar: root.getPropertyValue('--aa-nav-text').trim(),
                    };
                }"""
            )
            page.close()
            _check_styles(styles, label=label)
            if dark:
                if styles["navBgVar"] != "#0e1117" or styles["navTextVar"] != "#fafafa":
                    raise AssertionError(
                        f"dark theme expected #0e1117/#fafafa, got {styles['navBgVar']}/{styles['navTextVar']}"
                    )
            else:
                if styles["navBgVar"] != "#ffffff" or styles["navTextVar"] != "#31333f":
                    raise AssertionError(
                        f"light theme expected #ffffff/#31333f, got {styles['navBgVar']}/{styles['navTextVar']}"
                    )

        browser.close()

    print("OK: sidebar theme contrast valid for light and dark")
    return 0


if __name__ == "__main__":
    sys.exit(main())

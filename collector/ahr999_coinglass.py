from __future__ import annotations

from typing import Any

import pandas as pd

from collector.log import get_logger

logger = get_logger("ahr999_coinglass")

DEFAULT_PAGE_URL = "https://www.coinglass.com/zh/pro/i/ahr999"
SOURCE_COINGLASS = "coinglass"

_EXTRACT_CHART_JS = """() => {
  const all = document.querySelectorAll("div");
  for (const node of all) {
    const key = Object.keys(node).find((x) => x.startsWith("__reactFiber"));
    if (!key) continue;
    let fiber = node[key];
    for (let i = 0; i < 40 && fiber; i++) {
      const props = fiber.memoizedProps;
      const option = props && props.option;
      const series = option && option.series;
      const xAxis = option && option.xAxis && option.xAxis[0];
      const dates = xAxis && xAxis.data;
      if (
        Array.isArray(series) &&
        series.length >= 3 &&
        Array.isArray(dates) &&
        dates.length > 200 &&
        Array.isArray(series[2].data) &&
        series[2].data.length === dates.length
      ) {
        return {
          dates,
          avg: series[0].data,
          btc: series[1].data,
          ahr999: series[2].data,
        };
      }
      fiber = fiber.return;
    }
  }
  return null;
}"""


def _playwright_proxy(config: dict[str, Any]) -> dict[str, str] | None:
    proxy_cfg = config.get("proxy") or {}
    if not proxy_cfg.get("enabled"):
        return None
    server = (proxy_cfg.get("http") or proxy_cfg.get("https") or "").strip()
    if not server:
        return None
    return {"server": server}


def normalize_coinglass_date(value: Any) -> str:
    text = str(value).strip().replace("/", "-")
    ts = pd.Timestamp(text)
    return ts.date().isoformat()


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(number):
        return None
    return number


def rows_from_chart_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    dates = payload.get("dates") or []
    avgs = payload.get("avg") or []
    btcs = payload.get("btc") or []
    values = payload.get("ahr999") or []
    rows: list[dict[str, Any]] = []
    for i, raw_date in enumerate(dates):
        ahr999 = _to_float(values[i] if i < len(values) else None)
        btc_close = _to_float(btcs[i] if i < len(btcs) else None)
        if ahr999 is None or btc_close is None:
            continue
        ma200 = _to_float(avgs[i] if i < len(avgs) else None)
        rows.append(
            {
                "date": normalize_coinglass_date(raw_date),
                "btc_close": btc_close,
                "btc_ma200": ma200,
                "btc_gma200": ma200,
                "growth_value": None,
                "ahr999": ahr999,
                "formula_version": "coinglass",
                "source": SOURCE_COINGLASS,
                "coinglass_ahr999": ahr999,
                "calibration_delta": 0.0,
            }
        )
    rows.sort(key=lambda row: row["date"])
    return rows


def fetch_coinglass_ahr999_history(
    config: dict[str, Any],
    *,
    timeout_ms: int = 60000,
    settle_ms: int = 8000,
) -> list[dict[str, Any]]:
    """Read the CoinGlass AHR999 page chart (earliest available daily series)."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise RuntimeError(
            f"Playwright 不可用：{exc}. 请运行 `python -m playwright install chromium`。"
        ) from exc

    cfg = config.get("ahr999") or {}
    page_url = str(cfg.get("page_url") or cfg.get("calibration", {}).get("url") or DEFAULT_PAGE_URL)
    proxy = _playwright_proxy(config)
    user_agent = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

    with sync_playwright() as playwright:
        launch_kwargs: dict[str, Any] = {"headless": True}
        if proxy:
            launch_kwargs["proxy"] = proxy
        browser = playwright.chromium.launch(**launch_kwargs)
        try:
            context = browser.new_context(user_agent=user_agent, locale="zh-CN")
            page = context.new_page()
            page.goto(page_url, wait_until="domcontentloaded", timeout=timeout_ms)
            payload = None
            attempts = max(3, timeout_ms // 2000)
            for _ in range(attempts):
                page.wait_for_timeout(2000)
                payload = page.evaluate(_EXTRACT_CHART_JS)
                if payload:
                    break
            if not payload:
                raise RuntimeError(f"CoinGlass AHR999 图表数据为空: {page_url}")
        finally:
            browser.close()

    rows = rows_from_chart_payload(payload)
    if not rows:
        raise RuntimeError("CoinGlass AHR999 日线解析后为空")
    logger.info(
        "Fetched %s CoinGlass AHR999 rows (%s → %s)",
        len(rows),
        rows[0]["date"],
        rows[-1]["date"],
    )
    return rows

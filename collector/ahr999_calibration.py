from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.log import get_logger
from db.models import get_db, load_config
from db.repositories import ahr999 as ahr999_repo

logger = get_logger("ahr999_calibration")

COINGLASS_URL = "https://www.coinglass.com/pro/i/ahr999"


def ahr999_config(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("ahr999") or {}


def _extract_ahr999_from_html(html: str) -> float | None:
    patterns = [
        r'"ahr999"\s*:\s*([0-9.]+)',
        r'"AHR999"\s*:\s*([0-9.]+)',
        r'ahr999[^0-9]{0,20}([0-9]+\.[0-9]+)',
    ]
    for pattern in patterns:
        m = re.search(pattern, html, flags=re.IGNORECASE)
        if m:
            try:
                return float(m.group(1))
            except ValueError:
                continue
    return None


def fetch_coinglass_ahr999(config: dict[str, Any]) -> float | None:
    cal_cfg = (ahr999_config(config).get("calibration") or {})
    url = cal_cfg.get("url") or COINGLASS_URL
    proxy_cfg = config.get("proxy") or {}
    proxies = None
    if proxy_cfg.get("enabled") and proxy_cfg.get("http"):
        proxies = proxy_cfg.get("http")
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) alpha-analytics/1.0",
        "Accept": "text/html,application/json",
    }
    try:
        with httpx.Client(timeout=20, headers=headers, proxy=proxies, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            value = _extract_ahr999_from_html(resp.text)
            if value is not None:
                return value
            # try embedded JSON blobs
            for blob in re.findall(r"\{[^{}]{20,800}?ahr999[^{}]{0,200}?\}", resp.text, flags=re.I):
                try:
                    data = json.loads(blob)
                except json.JSONDecodeError:
                    continue
                for key in ("ahr999", "AHR999", "value", "index"):
                    if key in data:
                        try:
                            return float(data[key])
                        except (TypeError, ValueError):
                            pass
    except Exception as exc:
        logger.warning("CoinGlass fetch failed: %s", exc)
    return None


def run_calibration(config_path: Path | None = None) -> int:
    config = load_config(config_path)
    cfg = ahr999_config(config)
    cal_cfg = cfg.get("calibration") or {}
    if not cal_cfg.get("enabled", True):
        return 0

    coinglass = fetch_coinglass_ahr999(config)
    if coinglass is None:
        logger.warning("No CoinGlass AHR999 value fetched")
        return 0

    db = get_db(config)
    updated = 0
    with db.connect() as conn:
        latest = ahr999_repo.get_latest_daily(conn)
        if not latest or latest.get("ahr999") is None:
            return 0
        local = float(latest["ahr999"])
        delta = round(local - coinglass, 6)
        ahr999_repo.update_calibration(
            conn,
            latest["date"],
            coinglass_ahr999=coinglass,
            calibration_delta=delta,
        )
        updated = 1
        max_delta = float(cal_cfg.get("max_abs_delta", 0.03))
        if abs(delta) > max_delta:
            logger.warning(
                "AHR999 calibration drift: local=%.4f coinglass=%.4f delta=%.4f",
                local,
                coinglass,
                delta,
            )
    return updated


def main() -> None:
    parser = argparse.ArgumentParser(description="Calibrate local AHR999 against CoinGlass")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()
    count = run_calibration(args.config)
    print({"updated": count})


if __name__ == "__main__":
    main()

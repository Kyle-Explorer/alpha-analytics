from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from typing import Any

import httpx

from db.timezone import APP_TZ, parse_ts

ANNOUNCEMENTS_URL = (
    "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
)
ANNOUNCEMENTS_CATALOG_URL = (
    "https://www.binance.com/bapi/composite/v1/public/cms/article/catalog/list/query"
)
LISTING_CATALOG_IDS = (48, 49, 93, 128, 157, 161)
FALLBACK_LISTING_PAGES = (
    "https://www.binance.info/en/support/announcement/new-cryptocurrency-listing?c=48&navId=48",
    "https://www.binance.com/en/support/announcement/new-cryptocurrency-listing?c=48&navId=48",
)
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) alpha-analytics/1.0",
    "Accept": "application/json,text/html,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "clienttype": "web",
    "lang": "en",
    "Referer": "https://www.binance.com/en/support/announcement",
    "Origin": "https://www.binance.com",
}

TITLE_JSON_RE = re.compile(r'"title"\s*:\s*"([^"\\]{10,300})"')
CODE_JSON_RE = re.compile(r'"code"\s*:\s*"([a-f0-9]{16,64})"', re.I)
RELEASE_JSON_RE = re.compile(r'"releaseDate"\s*:\s*(\d{10,13})')


def _client(config: dict[str, Any]) -> httpx.Client:
    proxy_cfg = config.get("proxy") or {}
    use_env_proxy = bool(proxy_cfg.get("use_env"))
    proxies = None
    if proxy_cfg.get("enabled"):
        http_proxy = (proxy_cfg.get("http") or proxy_cfg.get("https") or "").strip()
        if not http_proxy and use_env_proxy:
            http_proxy = (
                os.environ.get("https_proxy")
                or os.environ.get("HTTPS_PROXY")
                or os.environ.get("http_proxy")
                or os.environ.get("HTTP_PROXY")
                or ""
            ).strip()
        if http_proxy:
            proxies = http_proxy
    return httpx.Client(
        timeout=20.0,
        headers=DEFAULT_HEADERS,
        proxy=proxies,
        follow_redirects=True,
        trust_env=False,
    )


def _article_ts(item: dict[str, Any]) -> datetime | None:
    for key in ("releaseDate", "publishDate", "createTime"):
        raw = item.get(key)
        if raw is None:
            continue
        if isinstance(raw, (int, float)):
            ms = int(raw)
            if ms < 10_000_000_000:
                ms *= 1000
            return datetime.fromtimestamp(ms / 1000, tz=APP_TZ)
        return parse_ts(str(raw))
    return None


def _flatten_articles(payload: dict[str, Any]) -> list[dict[str, Any]]:
    catalogs = (payload.get("data") or {}).get("catalogs") or []
    articles: list[dict[str, Any]] = []
    for catalog in catalogs:
        catalog_name = catalog.get("catalogName") or catalog.get("catalogId")
        for article in catalog.get("articles") or []:
            item = dict(article)
            item["_catalog_name"] = catalog_name
            articles.append(item)
    if not articles:
        for article in (payload.get("data") or {}).get("articles") or []:
            articles.append(dict(article))
    return articles


def _normalize_article(code: str, title: str, release_time: str | None, url: str, catalog_name: str | None, raw: dict) -> dict[str, Any]:
    return {
        "code": code,
        "title": title,
        "release_time": release_time,
        "url": url,
        "catalog_name": catalog_name,
        "raw_json": json.dumps(raw, ensure_ascii=False),
    }


def _parse_listing_titles_from_html(html: str, page_url: str) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for title in TITLE_JSON_RE.findall(html):
        title = title.replace("\\u0026", "&").strip()
        lower = title.lower()
        if not any(k in lower for k in ("will list", "listing", "上线")):
            continue
        if title in seen:
            continue
        seen.add(title)
        code = ""
        idx = html.find(title)
        if idx >= 0:
            window = html[max(0, idx - 400) : idx + 400]
            codes = CODE_JSON_RE.findall(window)
            if codes:
                code = codes[0]
        release_time = None
        if idx >= 0:
            window = html[max(0, idx - 800) : idx + 800]
            dates = RELEASE_JSON_RE.findall(window)
            if dates:
                ms = int(dates[0])
                if ms < 10_000_000_000:
                    ms *= 1000
                release_time = datetime.fromtimestamp(ms / 1000, tz=APP_TZ).isoformat()
        url = page_url
        if code:
            if "binance.info" in page_url:
                url = f"https://www.binance.info/en/support/announcement/detail/{code}"
            else:
                url = f"https://www.binance.com/en/support/announcement/{code}"
        results.append(
            _normalize_article(
                code or title,
                title,
                release_time,
                url,
                "fallback_html",
                {"title": title, "source": page_url},
            )
        )
    return results


def fetch_announcement_fallback_pages(config: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        with _client(config) as client:
            for page_url in FALLBACK_LISTING_PAGES:
                try:
                    resp = client.get(page_url)
                    if resp.status_code >= 400:
                        print(
                            f"Warning: announcement fallback page {page_url} -> HTTP {resp.status_code}",
                            file=sys.stderr,
                        )
                        continue
                    for item in _parse_listing_titles_from_html(resp.text, page_url):
                        if item["title"] in seen:
                            continue
                        seen.add(item["title"])
                        results.append(item)
                except Exception as exc:
                    print(f"Warning: announcement fallback failed for {page_url}: {exc}", file=sys.stderr)
    except Exception as exc:
        print(f"Warning: announcement fallback client failed: {exc}", file=sys.stderr)
    return results


def fetch_announcement_pages(
    config: dict[str, Any],
    *,
    page_size: int = 50,
    max_pages: int = 5,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    cms_errors = 0

    def _append_items(articles: list[dict[str, Any]]) -> None:
        for item in articles:
            title = (item.get("title") or "").strip()
            if not title or title in seen:
                continue
            seen.add(title)
            ts = _article_ts(item)
            code = str(item.get("code") or item.get("id") or title)
            url = f"https://www.binance.com/en/support/announcement/{code}" if code else ""
            results.append(
                _normalize_article(
                    code,
                    title,
                    ts.isoformat() if ts else None,
                    url,
                    item.get("_catalog_name"),
                    item,
                )
            )

    try:
        with _client(config) as client:
            for catalog_id in LISTING_CATALOG_IDS:
                for page_no in range(1, max_pages + 1):
                    body = {"catalogId": catalog_id, "pageNo": page_no, "pageSize": page_size}
                    try:
                        resp = client.post(ANNOUNCEMENTS_URL, json=body)
                        if resp.status_code == 403:
                            cms_errors += 1
                            break
                        resp.raise_for_status()
                        payload = resp.json()
                        articles = _flatten_articles(payload)
                        if not articles:
                            break
                        _append_items(articles)
                    except Exception:
                        cms_errors += 1
                        break

            for page_no in range(1, max_pages + 1):
                body = {"type": 1, "pageNo": page_no, "pageSize": page_size}
                try:
                    resp = client.post(ANNOUNCEMENTS_URL, json=body)
                    if resp.status_code == 403:
                        cms_errors += 1
                        break
                    resp.raise_for_status()
                    payload = resp.json()
                    articles = _flatten_articles(payload)
                    if not articles:
                        break
                    _append_items(articles)
                except Exception:
                    cms_errors += 1
                    break

            try:
                resp = client.post(ANNOUNCEMENTS_CATALOG_URL, json={"type": 1})
                if resp.status_code < 400:
                    payload = resp.json()
                    for catalog in (payload.get("data") or {}).get("catalogs") or []:
                        catalog_name = catalog.get("catalogName") or catalog.get("catalogId")
                        for article in catalog.get("articles") or []:
                            item = dict(article)
                            item["_catalog_name"] = catalog_name
                            _append_items([item])
            except Exception:
                cms_errors += 1
    except Exception:
        cms_errors += 1

    if not results:
        fallback = fetch_announcement_fallback_pages(config)
        for item in fallback:
            if item["title"] not in seen:
                seen.add(item["title"])
                results.append(item)
        if fallback:
            print(f"Announcement fallback loaded {len(fallback)} items", file=sys.stderr)
        elif cms_errors:
            print(
                "Warning: Binance CMS announcements unavailable (403/blocked); fallback also empty.",
                file=sys.stderr,
            )
    return results


def fetch_and_cache_announcements(
    config: dict[str, Any],
    conn=None,
    *,
    page_size: int = 50,
    max_pages: int = 5,
) -> int:
    articles = fetch_announcement_pages(config, page_size=page_size, max_pages=max_pages)
    if conn is None:
        from db.models import get_db

        db = get_db(config)
        with db.connect() as inner:
            return _write_announcement_cache(inner, articles)
    return _write_announcement_cache(conn, articles)


def _write_announcement_cache(conn, articles: list[dict[str, Any]]) -> int:
    from db.timezone import now_iso

    count = 0
    fetched_at = now_iso()
    for item in articles:
        code = item.get("code") or item.get("title")
        conn.execute(
            """
            INSERT INTO binance_announcement_cache (
                code, title, release_time, url, catalog_name, raw_json, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                title = excluded.title,
                release_time = excluded.release_time,
                url = excluded.url,
                catalog_name = excluded.catalog_name,
                raw_json = excluded.raw_json,
                fetched_at = excluded.fetched_at
            """,
            (
                code,
                item.get("title"),
                item.get("release_time"),
                item.get("url"),
                item.get("catalog_name"),
                item.get("raw_json"),
                fetched_at,
            ),
        )
        count += 1
    return count


def search_cached_announcements(
    conn,
    *,
    keywords: tuple[str, ...] = (),
    symbol: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT code, title, release_time, url, catalog_name, raw_json
        FROM binance_announcement_cache
        ORDER BY release_time DESC
        LIMIT ?
        """,
        (limit * 5,),
    ).fetchall()
    hits: list[dict[str, Any]] = []
    sym = (symbol or "").upper()
    for row in rows:
        title = row["title"] or ""
        body = row["raw_json"] or ""
        lower = f"{title} {body}".lower()
        if sym and sym not in title.upper() and sym not in body.upper():
            if keywords and not any(k in lower for k in keywords):
                continue
        elif keywords and not any(k in lower for k in keywords):
            continue
        hits.append(dict(row))
        if len(hits) >= limit:
            break
    return hits


def fetch_announcements_in_window(
    config: dict[str, Any],
    *,
    start: datetime,
    end: datetime,
    page_size: int = 50,
) -> list[dict[str, str]]:
    """Fetch Binance CMS announcements whose release time falls in [start, end)."""
    articles = fetch_announcement_pages(config, page_size=page_size, max_pages=3)
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in articles:
        title = item.get("title") or ""
        if not title or title in seen:
            continue
        ts = parse_ts(item.get("release_time") or "")
        if ts is None or not (start <= ts < end):
            continue
        seen.add(title)
        results.append(
            {
                "title": title,
                "time": ts.strftime("%Y-%m-%d %H:%M"),
                "url": item.get("url") or "",
            }
        )
    return results

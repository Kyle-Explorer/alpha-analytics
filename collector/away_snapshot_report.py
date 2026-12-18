from __future__ import annotations

import argparse
import re
import shutil
import struct
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from collector.alerts import EmailSendResult, send_email_with_attachments
from dashboard.analysis_navigation import build_analysis_jump_url
from db.models import get_db, load_config
from db.repositories import away_snapshots as snapshot_runs
from db.timezone import APP_TZ, now_datetime, now_iso, parse_ts

META_LAST_SENT_KEY = "away_snapshot_report_last_sent_key"
DEFAULT_VIEWPORT_WIDTH = 1440
DEFAULT_VIEWPORT_HEIGHT = 3200
VIEWPORT_PADDING_PX = 80
DEFAULT_SNAPSHOT_ROOT = ROOT / "data" / "away_snapshots"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SCHEDULED_SLOT_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\|(\d{2}:\d{2})$")
CaptureFn = Callable[..., list["SnapshotResult"]]
SendFn = Callable[..., EmailSendResult]


@dataclass(frozen=True)
class SnapshotResult:
    token_id: int
    symbol: str
    path: Path | None
    error: str | None = None


def away_snapshot_config(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("away_snapshot_report") or {}


def get_tier0_tokens(conn, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Tier-0 tokens for away snapshot mail.

    Include offline Alpha rows: API offline must not drop high-attention
    tokens from the away report (e.g. trading pause after a hack).
    """
    sql = """
        SELECT id, symbol, name, tier, spot_pair
        FROM tokens
        WHERE tier = 0
          AND is_stock = 0
        ORDER BY symbol ASC
    """
    rows = conn.execute(sql).fetchall()
    items = [dict(row) for row in rows]
    return items[:limit] if limit is not None else items


def parse_send_times(config: dict[str, Any]) -> list[str]:
    cfg = away_snapshot_config(config)
    raw = cfg.get("send_times") or ["09:00", "21:00"]
    times: list[str] = []
    for item in raw:
        text = str(item).strip()
        parts = text.split(":")
        if len(parts) != 2:
            continue
        try:
            hour = int(parts[0])
            minute = int(parts[1])
        except ValueError:
            continue
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            times.append(f"{hour:02d}:{minute:02d}")
    return times or ["09:00", "21:00"]


def retry_interval_minutes(config: dict[str, Any]) -> int:
    return max(1, int(away_snapshot_config(config).get("retry_interval_minutes", 10)))


def retry_window_hours(config: dict[str, Any]) -> float:
    return max(0.5, float(away_snapshot_config(config).get("retry_window_hours", 8)))


def snapshot_retention_days(config: dict[str, Any]) -> int:
    return max(1, int(away_snapshot_config(config).get("retention_days", 7)))


def min_png_size(config: dict[str, Any]) -> tuple[int, int]:
    cfg = away_snapshot_config(config)
    return (
        max(1, int(cfg.get("min_png_width", 320))),
        max(1, int(cfg.get("min_png_height", 400))),
    )


def snapshot_dir_name(slot_key: str) -> str:
    return slot_key.replace("|", "_").replace(":", "-")


def snapshot_output_dir(slot_key: str, *, root: Path | None = None) -> Path:
    path = (root or DEFAULT_SNAPSHOT_ROOT) / snapshot_dir_name(slot_key)
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_scheduled_slot_key(slot_key: str) -> bool:
    return bool(SCHEDULED_SLOT_RE.match(slot_key))


def parse_slot_datetime(slot_key: str) -> datetime | None:
    match = SCHEDULED_SLOT_RE.match(slot_key)
    if not match:
        return None
    day = datetime.strptime(match.group(1), "%Y-%m-%d").date()
    hour, minute = (int(part) for part in match.group(2).split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=APP_TZ)


def scheduled_send_key(config: dict[str, Any], *, now=None) -> str | None:
    current = now or now_datetime()
    current_time = f"{current.hour:02d}:{current.minute:02d}"
    if current_time not in parse_send_times(config):
        return None
    return f"{current.date().isoformat()}|{current_time}"


def active_slot_keys(config: dict[str, Any], *, now=None) -> list[str]:
    """Slots whose retry window still covers now, including after restarts."""
    current = now or now_datetime()
    window = timedelta(hours=retry_window_hours(config))
    keys: list[str] = []
    for send_time in parse_send_times(config):
        hour, minute = (int(part) for part in send_time.split(":"))
        for day_offset in (0, -1):
            day = current.date() + timedelta(days=day_offset)
            slot_dt = datetime(day.year, day.month, day.day, hour, minute, tzinfo=current.tzinfo)
            if slot_dt <= current < slot_dt + window:
                keys.append(f"{day.isoformat()}|{send_time}")
    return sorted(set(keys))


def slot_window_expired(slot_key: str, config: dict[str, Any], *, now=None) -> bool:
    slot_dt = parse_slot_datetime(slot_key)
    if slot_dt is None:
        return False
    current = now or now_datetime()
    return current >= slot_dt + timedelta(hours=retry_window_hours(config))


def should_send_now(config: dict[str, Any], conn, *, force: bool = False, now=None) -> tuple[bool, str | None]:
    cfg = away_snapshot_config(config)
    current = now or now_datetime()
    if not cfg.get("enabled", False) and not force:
        return False, None
    if force:
        return True, force_slot_key(current, record_send_key=True)
    keys = active_slot_keys(config, now=current)
    if not keys:
        return False, None
    key = keys[-1]
    last = conn.execute("SELECT value FROM app_meta WHERE key = ?", (META_LAST_SENT_KEY,)).fetchone()
    if last and last["value"] == key:
        run = snapshot_runs.get_run(conn, key)
        if run and run["status"] == snapshot_runs.STATUS_COMPLETE:
            return False, key
    return True, key


def force_slot_key(now: datetime | None = None, *, record_send_key: bool = True) -> str:
    current = now or now_datetime()
    kind = "force" if record_send_key else "preview"
    return f"{current.date().isoformat()}|{kind}|{current.strftime('%H%M%S')}"


def png_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[:8] != PNG_SIGNATURE:
        return None
    if data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0:
        return None
    return int(width), int(height)


def validate_snapshot_png(
    path: Path,
    *,
    min_width: int = 320,
    min_height: int = 400,
) -> str | None:
    """Return an error message if the PNG cannot be attached."""
    if not path.exists() or not path.is_file():
        return "截图文件不存在"
    size = path.stat().st_size
    if size <= 0:
        return "截图文件为空"
    try:
        data = path.read_bytes()
    except OSError as exc:
        return f"无法读取截图：{exc}"
    if len(data) < 8 or data[:8] != PNG_SIGNATURE:
        return "不是有效 PNG（签名不匹配）"
    dims = png_dimensions(data)
    if dims is None:
        return "PNG 缺少有效 IHDR 尺寸"
    width, height = dims
    if width < min_width or height < min_height:
        return f"PNG 尺寸过小（{width}x{height}，下限 {min_width}x{min_height}）"
    return None


def batch_attachments(
    items: list[SnapshotResult],
    *,
    max_count: int = 6,
    max_bytes: int = 8_000_000,
) -> list[list[SnapshotResult]]:
    batches: list[list[SnapshotResult]] = []
    current: list[SnapshotResult] = []
    current_bytes = 0
    count_limit = max(1, int(max_count))
    byte_limit = max(1, int(max_bytes))
    for item in items:
        if item.path is None:
            continue
        size = item.path.stat().st_size
        overflow = current and (
            len(current) >= count_limit or current_bytes + size > byte_limit
        )
        if overflow:
            batches.append(current)
            current = []
            current_bytes = 0
        current.append(item)
        current_bytes += size
    if current:
        batches.append(current)
    return batches


def cleanup_old_snapshot_dirs(
    root: Path | None = None,
    *,
    retention_days: int = 7,
    now=None,
) -> list[Path]:
    base = root or DEFAULT_SNAPSHOT_ROOT
    if not base.exists():
        return []
    current = now or now_datetime()
    cutoff = current - timedelta(days=max(1, int(retention_days)))
    removed: list[Path] = []
    for child in base.iterdir():
        if not child.is_dir():
            continue
        mtime = datetime.fromtimestamp(child.stat().st_mtime, tz=APP_TZ)
        if mtime < cutoff:
            shutil.rmtree(child, ignore_errors=True)
            removed.append(child)
    return removed


def should_attempt_run(
    run: dict[str, Any] | None,
    config: dict[str, Any],
    *,
    now=None,
    force: bool = False,
) -> bool:
    if force or run is None:
        return True
    if int(run.get("attempt_count") or 0) <= 0:
        return True
    if run["status"] in {snapshot_runs.STATUS_COMPLETE, snapshot_runs.STATUS_PARTIAL_FAILED}:
        return False
    current = now or now_datetime()
    last = parse_ts(run.get("updated_at"))
    if last is None:
        return True
    return current >= last + timedelta(minutes=retry_interval_minutes(config))


def slots_to_process(conn, config: dict[str, Any], *, now=None) -> list[str]:
    current = now or now_datetime()
    keys = set(active_slot_keys(config, now=current))
    for run in snapshot_runs.list_runs(conn, statuses=[snapshot_runs.STATUS_PENDING]):
        slot_key = str(run["slot_key"])
        if is_scheduled_slot_key(slot_key):
            keys.add(slot_key)
    due: list[str] = []
    for slot_key in sorted(keys):
        run = snapshot_runs.get_run(conn, slot_key)
        if run and run["status"] in {
            snapshot_runs.STATUS_COMPLETE,
            snapshot_runs.STATUS_PARTIAL_FAILED,
        }:
            continue
        due.append(slot_key)
    return due


def _analysis_url(base_url: str, token_id: int, symbol: str) -> str:
    base = base_url.rstrip("/") + "/"
    query = build_analysis_jump_url(token_id, symbol)
    return urljoin(base, query)


def needed_viewport_height(
    *,
    plot_bottom: float,
    doc_height: float,
    min_height: int = DEFAULT_VIEWPORT_HEIGHT,
    padding: int = VIEWPORT_PADDING_PX,
) -> int:
    """Viewport must cover the full Plotly card, not just the first screen."""
    return max(int(min_height), int(max(plot_bottom, doc_height) + padding))


def is_valid_analysis_card_element(
    *,
    wrapper_rect: dict[str, float],
    heading_rect: dict[str, float],
    plot_rects: list[dict[str, float]],
    min_plot_coverage_px: float = 2.0,
    min_extra_height_px: float = 200.0,
) -> bool:
    """Reject heading-only wrappers so we fall back to clip instead of a title PNG."""
    if not plot_rects:
        return False
    plots_bottom = max(float(rect["bottom"]) for rect in plot_rects)
    wrapper_top = float(wrapper_rect["top"])
    wrapper_bottom = float(wrapper_rect["bottom"])
    wrapper_height = wrapper_bottom - wrapper_top
    heading_height = max(0.0, float(heading_rect["bottom"]) - float(heading_rect["top"]))
    if wrapper_bottom < plots_bottom - min_plot_coverage_px:
        return False
    if wrapper_height < heading_height + min_extra_height_px:
        return False
    return True


def maybe_record_last_sent(
    conn,
    send_key: str | None,
    *,
    sent: bool,
    record_send_key: bool = True,
) -> None:
    if not sent or not send_key or not record_send_key:
        return
    conn.execute(
        """
        INSERT INTO app_meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (META_LAST_SENT_KEY, send_key),
    )


def _analysis_card_clip_bounds(
    *,
    heading_rect: dict[str, float],
    wrapper_rect: dict[str, float],
    plot_rects: list[dict[str, float]],
    doc_width: float,
    doc_height: float,
    scroll_x: float,
    scroll_y: float,
) -> dict[str, float]:
    plots_left = min(float(rect["left"]) for rect in plot_rects)
    plots_right = max(float(rect["right"]) for rect in plot_rects)
    plots_bottom = max(float(rect["bottom"]) for rect in plot_rects)

    x = max(0.0, min(float(wrapper_rect["left"]), float(heading_rect["left"]), plots_left) + scroll_x - 12.0)
    y = max(0.0, min(float(wrapper_rect["top"]), float(heading_rect["top"])) + scroll_y - 12.0)
    right = min(doc_width, max(float(wrapper_rect["right"]), plots_right) + scroll_x + 12.0)
    bottom = min(doc_height, max(float(wrapper_rect["bottom"]), plots_bottom) + scroll_y + 72.0)
    return {
        "x": x,
        "y": y,
        "width": max(320.0, right - x),
        "height": max(320.0, bottom - y),
    }


_FIND_ANALYSIS_CARD_JS = """
(symbol) => {
  const all = Array.from(document.querySelectorAll("h1,h2,h3,h4,[data-testid='stMarkdownContainer']"));
  const heading = all.find((el) => {
    const text = (el.innerText || el.textContent || "").trim();
    return text.includes(`${symbol} 单币分析`);
  });
  const plots = Array.from(document.querySelectorAll(".js-plotly-plot"))
    .filter((el) => {
      const rect = el.getBoundingClientRect();
      return rect.width > 200 && rect.height > 200;
    });
  if (!heading || plots.length === 0) {
    return null;
  }

  const headingRect = heading.getBoundingClientRect();
  const plotRects = plots.map((plot) => plot.getBoundingClientRect());
  const firstPlotRect = plotRects[0];
  const plotsBottom = Math.max(...plotRects.map((rect) => rect.bottom));
  let wrapper = heading;
  for (let i = 0; i < 12 && wrapper.parentElement; i += 1) {
    const parent = wrapper.parentElement;
    const rect = parent.getBoundingClientRect();
    if (
      rect.top <= headingRect.top + 2 &&
      rect.bottom >= plotsBottom - 2 &&
      rect.width >= firstPlotRect.width
    ) {
      wrapper = parent;
    }
  }
  const wrapperRect = wrapper.getBoundingClientRect();
  const scrollX = window.scrollX || document.documentElement.scrollLeft || 0;
  const scrollY = window.scrollY || document.documentElement.scrollTop || 0;
  return {
    headingRect,
    wrapperRect,
    plotRects,
    scrollX,
    scrollY,
    docWidth: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
    docHeight: Math.max(document.documentElement.scrollHeight, document.body.scrollHeight),
  };
}
"""


def _analysis_card_clip(page, symbol: str) -> dict[str, float] | None:
    payload = page.evaluate(_FIND_ANALYSIS_CARD_JS, symbol)
    if not payload:
        return None
    return _analysis_card_clip_bounds(
        heading_rect=payload["headingRect"],
        wrapper_rect=payload["wrapperRect"],
        plot_rects=payload["plotRects"],
        doc_width=float(payload["docWidth"]),
        doc_height=float(payload["docHeight"]),
        scroll_x=float(payload["scrollX"]),
        scroll_y=float(payload["scrollY"]),
    )


def _page_content_metrics(page) -> dict[str, float]:
    return page.evaluate(
        """
        () => {
          const scrollY = window.scrollY || document.documentElement.scrollTop || 0;
          const plots = Array.from(document.querySelectorAll(".js-plotly-plot"));
          const bottoms = plots.map((el) => el.getBoundingClientRect().bottom + scrollY);
          const heights = plots.map((el) =>
            Math.max(el.getBoundingClientRect().height, el.scrollHeight || 0)
          );
          return {
            plotBottom: bottoms.length ? Math.max(...bottoms) : 0,
            plotHeight: heights.length ? Math.max(...heights) : 0,
            docHeight: Math.max(
              document.documentElement.scrollHeight,
              document.body.scrollHeight || 0
            ),
          };
        }
        """
    )


def _wait_for_plotly_chart(page, *, timeout_ms: int, settle_seconds: float) -> None:
    page.wait_for_selector(".js-plotly-plot", timeout=timeout_ms)
    page.wait_for_timeout(int(max(settle_seconds, 0) * 1000))
    last_height = 0.0
    for _ in range(6):
        metrics = _page_content_metrics(page)
        height = float(metrics.get("plotHeight") or 0)
        if height > 200 and abs(height - last_height) < 8:
            return
        last_height = height
        page.wait_for_timeout(400)


def _expand_viewport_for_chart(page, *, width: int, min_height: int) -> None:
    metrics = _page_content_metrics(page)
    height = needed_viewport_height(
        plot_bottom=float(metrics.get("plotBottom") or 0),
        doc_height=float(metrics.get("docHeight") or 0),
        min_height=min_height,
    )
    current = page.viewport_size or {"width": width, "height": min_height}
    if height > int(current.get("height") or 0):
        page.set_viewport_size({"width": int(width), "height": int(height)})
        page.wait_for_timeout(300)


def _screenshot_analysis_card(page, symbol: str, out: Path, *, timeout_ms: int) -> bool:
    handle = page.evaluate_handle(
        """
        (symbol) => {
          const all = Array.from(document.querySelectorAll("h1,h2,h3,h4,[data-testid='stMarkdownContainer']"));
          const heading = all.find((el) => {
            const text = (el.innerText || el.textContent || "").trim();
            return text.includes(`${symbol} 单币分析`);
          });
          const plots = Array.from(document.querySelectorAll(".js-plotly-plot"))
            .filter((el) => {
              const rect = el.getBoundingClientRect();
              return rect.width > 200 && rect.height > 200;
            });
          if (!heading || plots.length === 0) {
            return null;
          }
          const headingRect = heading.getBoundingClientRect();
          const plotRects = plots.map((plot) => plot.getBoundingClientRect());
          const plotsBottom = Math.max(...plotRects.map((rect) => rect.bottom));
          const plotWidth = plotRects[0].width;
          let wrapper = heading;
          for (let i = 0; i < 12 && wrapper.parentElement; i += 1) {
            const parent = wrapper.parentElement;
            const rect = parent.getBoundingClientRect();
            if (
              rect.top <= headingRect.top + 2 &&
              rect.bottom >= plotsBottom - 2 &&
              rect.width >= plotWidth
            ) {
              wrapper = parent;
            }
          }
          return {
            element: wrapper,
            headingRect,
            wrapperRect: wrapper.getBoundingClientRect(),
            plotRects,
          };
        }
        """,
        symbol,
    )
    try:
        payload = handle.evaluate(
            """
            (obj) => {
              if (!obj || !obj.element) {
                return null;
              }
              return {
                headingRect: obj.headingRect,
                wrapperRect: obj.wrapperRect,
                plotRects: obj.plotRects,
              };
            }
            """
        )
        if not payload or not is_valid_analysis_card_element(
            wrapper_rect=payload["wrapperRect"],
            heading_rect=payload["headingRect"],
            plot_rects=payload["plotRects"],
        ):
            return False
        element = handle.evaluate_handle("obj => obj && obj.element").as_element()
        if element is None:
            return False
        element.screenshot(path=str(out), timeout=timeout_ms)
        return True
    finally:
        handle.dispose()


def capture_analysis_snapshots(
    tokens: list[dict[str, Any]],
    *,
    dashboard_url: str,
    output_dir: Path,
    timeout_seconds: int,
    settle_seconds: float,
    viewport: dict[str, int],
    crop_to_analysis_card: bool = True,
    min_png_width: int = 320,
    min_png_height: int = 400,
) -> list[SnapshotResult]:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        message = (
            f"Playwright 不可用：{exc}. "
            "请运行 `python -m playwright install chromium` 后重试。"
        )
        return [
            SnapshotResult(int(t["id"]), str(t["symbol"]), None, message)
            for t in tokens
        ]

    results: list[SnapshotResult] = []
    timeout_ms = int(timeout_seconds * 1000)
    viewport_width = int(viewport.get("width", DEFAULT_VIEWPORT_WIDTH))
    min_height = int(viewport.get("height", DEFAULT_VIEWPORT_HEIGHT))
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as exc:
            message = (
                f"Chromium 启动失败：{exc}. "
                "请运行 `python -m playwright install chromium` 后重试。"
            )
            return [
                SnapshotResult(int(t["id"]), str(t["symbol"]), None, message)
                for t in tokens
            ]
        try:
            for token in tokens:
                token_id = int(token["id"])
                symbol = str(token["symbol"])
                page = browser.new_page(
                    viewport={
                        "width": viewport_width,
                        "height": min_height,
                    }
                )
                try:
                    url = _analysis_url(dashboard_url, token_id, symbol)
                    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                    _wait_for_plotly_chart(
                        page, timeout_ms=timeout_ms, settle_seconds=settle_seconds
                    )
                    _expand_viewport_for_chart(page, width=viewport_width, min_height=min_height)
                    _wait_for_plotly_chart(page, timeout_ms=timeout_ms, settle_seconds=0.4)
                    out = output_dir / f"{symbol}_{token_id}.png"
                    captured = False
                    if crop_to_analysis_card:
                        captured = _screenshot_analysis_card(
                            page, symbol, out, timeout_ms=timeout_ms
                        )
                        if not captured:
                            clip = _analysis_card_clip(page, symbol)
                            if clip:
                                page.screenshot(
                                    path=str(out),
                                    clip=clip,
                                    timeout=timeout_ms,
                                )
                                captured = True
                    if not captured:
                        page.screenshot(path=str(out), full_page=True, timeout=timeout_ms)
                    invalid = validate_snapshot_png(
                        out, min_width=min_png_width, min_height=min_png_height
                    )
                    if invalid:
                        results.append(SnapshotResult(token_id, symbol, out, invalid))
                    else:
                        results.append(SnapshotResult(token_id, symbol, out))
                except Exception as exc:
                    results.append(SnapshotResult(token_id, symbol, None, str(exc)[:500]))
                finally:
                    page.close()
        finally:
            browser.close()
    return results


def build_email_body(
    *,
    tokens: list[dict[str, Any]],
    results: list[SnapshotResult],
    truncated: bool,
    slot_key: str | None = None,
    batch_index: int | None = None,
    batch_count: int | None = None,
    delivered_count: int | None = None,
) -> str:
    success = [r for r in results if r.path is not None and not r.error]
    failed = [r for r in results if r.error]
    lines = [
        "Alpha Analytics 外出守护快照",
        "",
        f"生成时间：{now_iso()}",
        f"0 级代币数：{len(tokens)}",
        f"成功截图：{len(success)}",
        f"失败：{len(failed)}",
    ]
    if slot_key:
        lines.append(f"时段：{slot_key}")
    if batch_index is not None and batch_count is not None:
        lines.append(f"批次：{batch_index}/{batch_count}")
    if delivered_count is not None:
        lines.append(f"本批投递：{delivered_count}")
    if truncated:
        lines.append("注意：本次代币数量超过单封上限，已截断发送。")
    if failed:
        lines.extend(["", "## 失败项"])
        lines.extend(f"- {r.symbol} (id={r.token_id}): {r.error}" for r in failed)
    return "\n".join(lines)


def _default_send_fn(
    config: dict[str, Any],
    subject: str,
    body: str,
    attachments: list[Path],
) -> EmailSendResult:
    try:
        return send_email_with_attachments(
            config, subject, body, attachments, log_prefix="[away_snapshot]"
        )
    except Exception as exc:
        return EmailSendResult(sent=False, error=str(exc)[:500])


def _finalize_status(
    *,
    expected_ids: set[int],
    delivered_ids: set[int],
    slot_key: str,
    config: dict[str, Any],
    now,
    force: bool,
) -> str:
    if expected_ids and expected_ids <= delivered_ids:
        return snapshot_runs.STATUS_COMPLETE
    if not force and slot_window_expired(slot_key, config, now=now):
        return snapshot_runs.STATUS_PARTIAL_FAILED
    return snapshot_runs.STATUS_PENDING


def process_snapshot_slot(
    conn,
    config: dict[str, Any],
    slot_key: str,
    *,
    tokens: list[dict[str, Any]],
    truncated: bool = False,
    force: bool = False,
    record_send_key: bool = True,
    now=None,
    capture_fn: CaptureFn | None = None,
    send_fn: SendFn | None = None,
    output_root: Path | None = None,
) -> str:
    current = now or now_datetime()
    cfg = away_snapshot_config(config)
    output_dir = snapshot_output_dir(slot_key, root=output_root)
    run = snapshot_runs.get_run(conn, slot_key)

    if run and run["status"] == snapshot_runs.STATUS_COMPLETE:
        return snapshot_runs.STATUS_COMPLETE
    if run and run["status"] == snapshot_runs.STATUS_PARTIAL_FAILED and not force:
        return snapshot_runs.STATUS_PARTIAL_FAILED

    if run is None:
        expected_tokens = [
            {"id": int(token["id"]), "symbol": str(token["symbol"])} for token in tokens
        ]
        run = snapshot_runs.create_run(
            conn,
            slot_key=slot_key,
            expected_tokens=expected_tokens,
            output_dir=str(output_dir),
            now=current,
        )
    expected_tokens = list(run["expected_tokens"])
    expected_ids = {int(item["id"]) for item in expected_tokens}
    delivered_ids = set(int(token_id) for token_id in run["delivered_token_ids"])

    if expected_ids and expected_ids <= delivered_ids:
        snapshot_runs.update_run(
            conn,
            slot_key,
            status=snapshot_runs.STATUS_COMPLETE,
            delivered_token_ids=sorted(delivered_ids),
            failed=run["failed"],
            attempt_count=int(run["attempt_count"]),
            attachment_count=int(run["attachment_count"]),
            attachment_bytes=int(run["attachment_bytes"]),
            last_smtp_at=run.get("last_smtp_at"),
            last_message_id=run.get("last_message_id"),
            last_error=None,
            output_dir=str(output_dir),
            message_ids=list(run.get("message_ids") or []),
            now=current,
        )
        if is_scheduled_slot_key(slot_key):
            maybe_record_last_sent(conn, slot_key, sent=True, record_send_key=record_send_key)
        return snapshot_runs.STATUS_COMPLETE

    expired = slot_window_expired(slot_key, config, now=current)
    if expired and not should_attempt_run(run, config, now=current, force=force) and not force:
        status = _finalize_status(
            expected_ids=expected_ids,
            delivered_ids=delivered_ids,
            slot_key=slot_key,
            config=config,
            now=current,
            force=force,
        )
        if status == snapshot_runs.STATUS_PARTIAL_FAILED:
            snapshot_runs.update_run(
                conn,
                slot_key,
                status=status,
                delivered_token_ids=sorted(delivered_ids),
                failed=run["failed"],
                attempt_count=int(run["attempt_count"]),
                attachment_count=int(run["attachment_count"]),
                attachment_bytes=int(run["attachment_bytes"]),
                last_smtp_at=run.get("last_smtp_at"),
                last_message_id=run.get("last_message_id"),
                last_error=run.get("last_error") or "重试窗口已结束",
                output_dir=str(output_dir),
                message_ids=list(run.get("message_ids") or []),
                now=current,
            )
            print(f"[away_snapshot] slot={slot_key} marked partial_failed (retry window elapsed)")
        return status

    if not should_attempt_run(run, config, now=current, force=force):
        return str(run["status"])

    pending_tokens = [
        item for item in expected_tokens if int(item["id"]) not in delivered_ids
    ]
    min_width, min_height = min_png_size(config)
    print(
        f"[away_snapshot] slot={slot_key} capturing {len(pending_tokens)} undelivered "
        f"token(s); expected={len(expected_tokens)} delivered={len(delivered_ids)}"
    )
    # Release SQLite locks before Playwright; a 12-token capture can take minutes.
    conn.commit()
    capture = capture_fn or capture_analysis_snapshots
    results = capture(
        pending_tokens,
        dashboard_url=str(cfg.get("dashboard_url") or "http://localhost:8501"),
        output_dir=output_dir,
        timeout_seconds=int(cfg.get("screenshot_timeout_seconds", 45)),
        settle_seconds=float(cfg.get("page_settle_seconds", 3)),
        viewport=cfg.get("viewport") or {},
        crop_to_analysis_card=bool(cfg.get("crop_to_analysis_card", True)),
        min_png_width=min_width,
        min_png_height=min_height,
    )

    failed = dict(run["failed"])
    valid: list[SnapshotResult] = []
    for result in results:
        token_key = str(result.token_id)
        if result.error or result.path is None:
            failed[token_key] = result.error or "截图失败"
            continue
        invalid = validate_snapshot_png(
            result.path, min_width=min_width, min_height=min_height
        )
        if invalid:
            failed[token_key] = invalid
            continue
        failed.pop(token_key, None)
        valid.append(result)

    attempt_count = int(run["attempt_count"]) + 1
    last_error = None
    last_smtp_at = run.get("last_smtp_at")
    last_message_id = run.get("last_message_id")
    message_ids = list(run.get("message_ids") or [])
    attachment_count = int(run["attachment_count"])
    attachment_bytes = int(run["attachment_bytes"])

    print(
        f"[away_snapshot] slot={slot_key} attempt={attempt_count} "
        f"expected={len(expected_tokens)} pending={len(pending_tokens)} "
        f"valid={len(valid)} failed={len(failed)} time={now_iso()}"
    )

    if not valid:
        last_error = "零有效附件，跳过 SMTP"
        print(
            f"[away_snapshot] slot={slot_key} zero valid PNGs; SMTP not called; "
            f"marker not written"
        )
        status = _finalize_status(
            expected_ids=expected_ids,
            delivered_ids=delivered_ids,
            slot_key=slot_key,
            config=config,
            now=current,
            force=force,
        )
        snapshot_runs.update_run(
            conn,
            slot_key,
            status=status,
            delivered_token_ids=sorted(delivered_ids),
            failed=failed,
            attempt_count=attempt_count,
            attachment_count=attachment_count,
            attachment_bytes=attachment_bytes,
            last_smtp_at=last_smtp_at,
            last_message_id=last_message_id,
            last_error=last_error,
            output_dir=str(output_dir),
            message_ids=message_ids,
            now=current,
        )
        return status

    batches = batch_attachments(
        valid,
        max_count=int(cfg.get("max_attachments_per_batch", 6)),
        max_bytes=int(cfg.get("max_batch_bytes", 8_000_000)),
    )
    sender = send_fn or _default_send_fn
    smtp_failed = False
    for batch_index, batch in enumerate(batches, start=1):
        paths = [item.path for item in batch if item.path is not None]
        batch_bytes = sum(path.stat().st_size for path in paths)
        token_labels = ",".join(f"{item.symbol}:{item.token_id}" for item in batch)
        subject = (
            f"[Alpha Analytics] 外出守护快照 {slot_key} "
            f"批次 {batch_index}/{len(batches)}"
        )
        body = build_email_body(
            tokens=expected_tokens,
            results=results,
            truncated=truncated,
            slot_key=slot_key,
            batch_index=batch_index,
            batch_count=len(batches),
            delivered_count=len(batch),
        )
        result = sender(config, subject, body, paths)
        if result.sent:
            for item in batch:
                delivered_ids.add(int(item.token_id))
                failed.pop(str(item.token_id), None)
            attachment_count += len(paths)
            attachment_bytes += batch_bytes
            last_smtp_at = now_iso()
            last_message_id = result.message_id
            if result.message_id:
                message_ids.append(result.message_id)
            print(
                f"[away_snapshot] SMTP accepted slot={slot_key} "
                f"batch={batch_index}/{len(batches)} tokens={token_labels} "
                f"attachments={len(paths)} bytes={batch_bytes} "
                f"message-id={result.message_id or '-'} time={last_smtp_at}"
            )
        else:
            smtp_failed = True
            last_error = result.error or "SMTP 未接受"
            for item in batch:
                failed[str(item.token_id)] = last_error
            print(
                f"[away_snapshot] SMTP failed slot={slot_key} "
                f"batch={batch_index}/{len(batches)} tokens={token_labels} "
                f"error={last_error}",
                file=sys.stderr,
            )
            break

    status = _finalize_status(
        expected_ids=expected_ids,
        delivered_ids=delivered_ids,
        slot_key=slot_key,
        config=config,
        now=current,
        force=force,
    )
    if smtp_failed and last_error is None:
        last_error = "SMTP 未接受"
    snapshot_runs.update_run(
        conn,
        slot_key,
        status=status,
        delivered_token_ids=sorted(delivered_ids),
        failed=failed,
        attempt_count=attempt_count,
        attachment_count=attachment_count,
        attachment_bytes=attachment_bytes,
        last_smtp_at=last_smtp_at,
        last_message_id=last_message_id,
        last_error=last_error,
        output_dir=str(output_dir),
        message_ids=message_ids,
        now=current,
    )
    if status == snapshot_runs.STATUS_COMPLETE and is_scheduled_slot_key(slot_key):
        maybe_record_last_sent(conn, slot_key, sent=True, record_send_key=record_send_key)
        print(f"[away_snapshot] slot={slot_key} complete; last-sent marker updated")
    elif status == snapshot_runs.STATUS_COMPLETE:
        print(f"[away_snapshot] slot={slot_key} complete (preview/force, marker unchanged)")
    elif status == snapshot_runs.STATUS_PARTIAL_FAILED:
        print(f"[away_snapshot] slot={slot_key} partial_failed; files and errors retained")
    return status


def check_away_snapshot_health(
    config: dict[str, Any] | None = None,
    conn=None,
    *,
    now=None,
) -> list[str]:
    loaded = config or load_config()
    cfg = away_snapshot_config(loaded)
    if not cfg.get("enabled", False):
        return []
    current = now or now_datetime()
    grace = timedelta(minutes=max(1, int(cfg.get("missing_slot_grace_minutes", 20))))
    lookback = timedelta(hours=max(retry_window_hours(loaded) * 2, 24))
    pending_alert = timedelta(hours=max(0.25, float(cfg.get("pending_alert_hours", 2))))
    reasons: list[str] = []
    checked_keys: set[str] = set()

    def _inspect(slot_key: str, run: dict[str, Any] | None, *, last_sent: str | None) -> None:
        if slot_key in checked_keys:
            return
        checked_keys.add(slot_key)
        if not is_scheduled_slot_key(slot_key):
            return
        if run is None:
            if last_sent == slot_key:
                return
            reasons.append(f"外出快照漏发：最近应发送时段 {slot_key} 无运行记录")
            return
        status = run["status"]
        if status == snapshot_runs.STATUS_COMPLETE:
            if int(run.get("attachment_count") or 0) <= 0:
                reasons.append(f"外出快照零附件：时段 {slot_key} 标记完成但无有效 PNG")
            return
        if int(run.get("attempt_count") or 0) >= 1 and int(run.get("attachment_count") or 0) <= 0:
            reasons.append(f"外出快照零附件：时段 {slot_key} 无有效 PNG，未发送邮件")
        if status == snapshot_runs.STATUS_PARTIAL_FAILED:
            reasons.append(
                f"外出快照部分失败：时段 {slot_key} 仍有未投递代币"
                f"（已投递 {len(run.get('delivered_token_ids') or [])}/"
                f"{run.get('expected_count') or 0}）"
            )
            return
        created = parse_ts(run.get("created_at"))
        if status == snapshot_runs.STATUS_PENDING and created and current - created >= pending_alert:
            reasons.append(
                f"外出快照长期未完成：时段 {slot_key} 状态 pending，"
                f"已尝试 {run.get('attempt_count') or 0} 次"
            )
        elif status == snapshot_runs.STATUS_PENDING and slot_window_expired(
            slot_key, loaded, now=current
        ):
            reasons.append(
                f"外出快照长期未完成：时段 {slot_key} 重试窗口已结束仍为 pending"
            )

    def _scan(active_conn) -> None:
        last_row = active_conn.execute(
            "SELECT value FROM app_meta WHERE key = ?",
            (META_LAST_SENT_KEY,),
        ).fetchone()
        last_sent = last_row["value"] if last_row else None
        latest_due: tuple[datetime, str] | None = None
        for send_time in parse_send_times(loaded):
            hour, minute = (int(part) for part in send_time.split(":"))
            for day_offset in (0, -1, -2):
                day = current.date() + timedelta(days=day_offset)
                slot_dt = datetime(day.year, day.month, day.day, hour, minute, tzinfo=current.tzinfo)
                if slot_dt + grace > current or slot_dt < current - lookback:
                    continue
                slot_key = f"{day.isoformat()}|{send_time}"
                if latest_due is None or slot_dt > latest_due[0]:
                    latest_due = (slot_dt, slot_key)
        if latest_due is not None:
            slot_key = latest_due[1]
            _inspect(
                slot_key,
                snapshot_runs.get_run(active_conn, slot_key),
                last_sent=last_sent,
            )
        for run in snapshot_runs.list_runs(
            active_conn,
            statuses=[snapshot_runs.STATUS_PENDING, snapshot_runs.STATUS_PARTIAL_FAILED],
        ):
            _inspect(str(run["slot_key"]), run, last_sent=last_sent)

    if conn is not None:
        _scan(conn)
        return reasons
    db = get_db(loaded)
    with db.connect() as active_conn:
        _scan(active_conn)
    return reasons


def send_away_snapshot_report(
    config_path: Path | None = None,
    *,
    force: bool = False,
    print_tokens: bool = False,
    record_send_key: bool = True,
    now=None,
    capture_fn: CaptureFn | None = None,
    send_fn: SendFn | None = None,
    output_root: Path | None = None,
) -> bool:
    config = load_config(config_path)
    cfg = away_snapshot_config(config)
    db = get_db(config)
    db.init_schema()
    current = now or now_datetime()
    max_tokens = int(cfg.get("max_tokens_per_email", 20))
    cleanup_old_snapshot_dirs(
        output_root or DEFAULT_SNAPSHOT_ROOT,
        retention_days=snapshot_retention_days(config),
        now=current,
    )

    with db.connect() as conn:
        all_tokens = get_tier0_tokens(conn)
        if print_tokens:
            for token in all_tokens:
                print(f"{token['id']}\t{token['symbol']}\t{token.get('name') or ''}")
            return True

        if force:
            keys = [force_slot_key(current, record_send_key=record_send_key)]
        else:
            if not cfg.get("enabled", False):
                print("[away_snapshot] Not due or disabled")
                return False
            keys = slots_to_process(conn, config, now=current)

        if not keys:
            print("[away_snapshot] Not due or disabled")
            return False

        tokens = all_tokens[:max_tokens]
        truncated = len(all_tokens) > len(tokens)

    any_smtp = False
    for slot_key in keys:
        with db.connect() as conn:
            status = process_snapshot_slot(
                conn,
                config,
                slot_key,
                tokens=tokens,
                truncated=truncated,
                force=force,
                record_send_key=record_send_key,
                now=current,
                capture_fn=capture_fn,
                send_fn=send_fn,
                output_root=output_root,
            )
            run = snapshot_runs.get_run(conn, slot_key)
            if run and int(run.get("attachment_count") or 0) > 0:
                any_smtp = True
            print(f"[away_snapshot] slot={slot_key} status={status}")
    return any_smtp


def run_scheduler_loop(config_path: Path | None = None) -> None:
    config = load_config(config_path)
    cfg = away_snapshot_config(config)
    print(
        "[away_snapshot] Scheduler started, "
        f"enabled={cfg.get('enabled')} "
        f"send_times={parse_send_times(config)} "
        f"retry_interval={retry_interval_minutes(config)}m "
        f"retry_window={retry_window_hours(config):g}h"
    )
    while True:
        try:
            send_away_snapshot_report(config_path)
        except Exception as exc:
            print(f"[away_snapshot] Error: {exc}", file=sys.stderr)
        time.sleep(60)


def main() -> None:
    parser = argparse.ArgumentParser(description="Email tier-0 analysis page screenshots")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--once", action="store_true", help="Run one due check now")
    parser.add_argument("--force", action="store_true", help="Send once even outside schedule/disabled")
    parser.add_argument(
        "--no-record-send-key",
        action="store_true",
        help="Send without updating the daily snapshot sent marker",
    )
    parser.add_argument("--print-tokens", action="store_true", help="List tier-0 tokens without sending")
    args = parser.parse_args()

    if args.once or args.force or args.print_tokens:
        ok = send_away_snapshot_report(
            args.config,
            force=args.force,
            print_tokens=args.print_tokens,
            record_send_key=not args.no_record_send_key,
        )
        raise SystemExit(0 if ok else 1)
    run_scheduler_loop(args.config)


if __name__ == "__main__":
    main()

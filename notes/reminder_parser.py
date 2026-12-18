from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from db.timezone import now_datetime

KIND_PRICE = "price_threshold"
KIND_METRIC_CHANGE = "metric_change"
KIND_SCHEDULED = "scheduled"
KIND_FUTURES_LISTED = "futures_listed"
OP_CHANGE_LTE = "change_lte"
OP_CHANGE_GTE = "change_gte"
OP_CHANGE_ABS_GTE = "change_abs_gte"

METRIC_LABELS = {
    "price": "价格",
    "top10_pct": "前十占比",
    "holders": "持币地址数",
    "smart_money_pct": "聪明钱占比",
    "kol_pct": "KOL占比",
    "dev_pct": "开发者占比",
}

_COHORT_METRIC_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("smart_money_pct", ("聪明钱", "smart money", "smartmoney")),
    ("kol_pct", ("kol占比", "kol", "网红")),
    ("dev_pct", ("开发者占比", "开发者", "dev占比", "dev")),
    ("top10_pct", ("前十占比", "前十", "top10")),
)


@dataclass(frozen=True)
class ParsedReminderDraft:
    label: str
    condition: dict[str, Any]
    trigger_mode: str = "recurring"
    cooldown_hours: float = 12.0


def _price_draft(operator: str, threshold: float, note: str) -> ParsedReminderDraft:
    op_label = "<=" if operator == "lte" else ">="
    return ParsedReminderDraft(
        label=f"价格 {op_label} {threshold:g}",
        condition={
            "kind": KIND_PRICE,
            "metric": "price",
            "operator": operator,
            "threshold": threshold,
        },
        trigger_mode="once" if "一次性" in note else "recurring",
    )


def _metric_change_draft(
    metric: str,
    operator: str,
    threshold: float,
    window_minutes: int,
    note: str,
) -> ParsedReminderDraft:
    metric_label = METRIC_LABELS[metric]
    hours = max(1, window_minutes // 60)
    if operator == OP_CHANGE_ABS_GTE:
        change_text = f"|Δ| ≥ {abs(threshold):g}"
    else:
        sign = "+" if threshold >= 0 else ""
        op_symbol = "≤" if operator == OP_CHANGE_LTE else "≥"
        change_text = f"{op_symbol} {sign}{threshold:g}"
    return ParsedReminderDraft(
        label=f"{metric_label} {hours}小时变化 {change_text}",
        condition={
            "kind": KIND_METRIC_CHANGE,
            "metric": metric,
            "operator": operator,
            "threshold": threshold,
            "window_minutes": window_minutes,
        },
        trigger_mode="once" if "一次性" in note else "recurring",
    )


def _scheduled_draft(target_iso: str, note: str) -> ParsedReminderDraft:
    return ParsedReminderDraft(
        label=f"定时复查 {target_iso[:16]}",
        condition={
            "kind": KIND_SCHEDULED,
            "scheduled_at": target_iso,
        },
        trigger_mode="once",
        cooldown_hours=0,
    )


def _parse_price(note: str) -> ParsedReminderDraft | None:
    down_patterns = [
        r"价格.*?跌(?:到|至|破)?\s*(\d+(?:\.\d+)?)",
        r"跌(?:到|至|破)\s*(\d+(?:\.\d+)?)",
        r"(\d+(?:\.\d+)?)\s*(?:以下|下方|之下).*?(?:买|提醒|再看)",
    ]
    up_patterns = [
        r"价格.*?涨(?:到|至|破)?\s*(\d+(?:\.\d+)?)",
        r"涨(?:到|至|破)\s*(\d+(?:\.\d+)?)",
        r"(\d+(?:\.\d+)?)\s*(?:以上|上方|之上).*?(?:卖|提醒|再看)",
    ]
    for pattern in down_patterns:
        m = re.search(pattern, note, flags=re.IGNORECASE)
        if m:
            return _price_draft("lte", float(m.group(1)), note)
    for pattern in up_patterns:
        m = re.search(pattern, note, flags=re.IGNORECASE)
        if m:
            return _price_draft("gte", float(m.group(1)), note)
    return None


def _parse_window_hours(note: str, default_hours: float = 2.0) -> int:
    if re.search(r"单日|当日|一天内|一天里|日内", note):
        return 24 * 60
    m = re.search(r"(\d+(?:\.\d+)?)\s*天内", note)
    if m:
        return max(1, int(float(m.group(1)) * 24 * 60))
    m = re.search(r"(\d+(?:\.\d+)?)\s*小时", note)
    if m:
        return max(1, int(float(m.group(1)) * 60))
    if "短时间" in note or "短时" in note:
        return int(default_hours * 60)
    return int(default_hours * 60)


_NUM_PCT = r"(\d+(?:\.\d+)?)\s*%?"


def _search_down_change(note: str) -> re.Match[str] | None:
    return re.search(
        rf"(?:下降|降低|减少|下跌|回落)\s*(?:超过|了)?\s*{_NUM_PCT}",
        note,
        flags=re.IGNORECASE,
    )


def _search_up_change(note: str) -> re.Match[str] | None:
    return re.search(
        rf"(?:上升|升高|增加|上涨)\s*(?:超过|了)?\s*{_NUM_PCT}",
        note,
        flags=re.IGNORECASE,
    )


def _search_abs_change(note: str) -> re.Match[str] | None:
    return re.search(
        rf"(?:变化|变动|波动|涨跌)(?:幅度)?\s*(?:超过|大于|超了)\s*{_NUM_PCT}",
        note,
        flags=re.IGNORECASE,
    )


def _detect_cohort_metric(note: str) -> str | None:
    lowered = note.lower()
    for metric, aliases in _COHORT_METRIC_ALIASES:
        for alias in aliases:
            if alias.lower() in lowered:
                return metric
    return None


def _parse_cohort_change(note: str, default_window_hours: float = 2.0) -> ParsedReminderDraft | None:
    metric = _detect_cohort_metric(note)
    if metric is None:
        return None
    # Holders address-count phrasing is handled separately.
    if metric == "top10_pct" and ("持币" in note or "地址" in note) and "前十" not in note and "top10" not in note.lower():
        return None
    window_minutes = _parse_window_hours(note, default_window_hours)
    down = _search_down_change(note)
    up = _search_up_change(note)
    abs_change = _search_abs_change(note)
    if down:
        return _metric_change_draft(
            metric,
            OP_CHANGE_LTE,
            -float(down.group(1)),
            window_minutes,
            note,
        )
    if up:
        return _metric_change_draft(
            metric,
            OP_CHANGE_GTE,
            float(up.group(1)),
            window_minutes,
            note,
        )
    if abs_change:
        return _metric_change_draft(
            metric,
            OP_CHANGE_ABS_GTE,
            abs(float(abs_change.group(1))),
            window_minutes,
            note,
        )
    return None


def _parse_top10_change(note: str, default_window_hours: float = 2.0) -> ParsedReminderDraft | None:
    # Kept for compatibility; cohort parser covers top10 plus smart money / KOL / dev.
    if "前十" not in note and "top10" not in note.lower():
        return None
    return _parse_cohort_change(note, default_window_hours)


def _parse_holders_change(note: str, default_window_hours: float = 2.0) -> ParsedReminderDraft | None:
    if "持币" not in note and "地址" not in note:
        return None
    window_minutes = _parse_window_hours(note, default_window_hours)
    down = re.search(
        r"(?:持币|地址).*?(?:减少|下降|降低)\s*(\d+)",
        note,
    )
    up = re.search(
        r"(?:持币|地址).*?(?:增加|上升|升高)\s*(\d+)",
        note,
    )
    if down:
        return _metric_change_draft(
            "holders",
            OP_CHANGE_LTE,
            -float(down.group(1)),
            window_minutes,
            note,
        )
    if up:
        return _metric_change_draft(
            "holders",
            OP_CHANGE_GTE,
            float(up.group(1)),
            window_minutes,
            note,
        )
    return None


_FUTURES_LISTED_RE = re.compile(
    r"(上(?:了)?合约|开通合约|开(?:了)?合约|上(?:了)?永续|list(?:ed)?\s+futures)",
    flags=re.IGNORECASE,
)
_REMINDER_INTENT_RE = re.compile(r"提醒|告诉|通知|盯着|叫我")
_HYPOTHETICAL_RE = re.compile(r"如果|一旦|等|要是|假如|待|还没")
_ALREADY_LISTED_RE = re.compile(r"已(?:经)?上(?:了)?合约|已经开通合约")


def _parse_futures_listed(note: str) -> ParsedReminderDraft | None:
    if not _FUTURES_LISTED_RE.search(note):
        return None
    if _ALREADY_LISTED_RE.search(note) and (
        _parse_price(note) or _parse_cohort_change(note) or _parse_holders_change(note)
    ):
        return None
    if not (_REMINDER_INTENT_RE.search(note) or _HYPOTHETICAL_RE.search(note)):
        return None
    return ParsedReminderDraft(
        label="上合约提醒",
        condition={"kind": KIND_FUTURES_LISTED},
        trigger_mode="once",
        cooldown_hours=0,
    )


def _parse_scheduled(note: str) -> ParsedReminderDraft | None:
    now = now_datetime()
    if "明天早上" in note or "明早" in note:
        target = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        return _scheduled_draft(target.isoformat(), note)
    m = re.search(r"(\d+)\s*天(?:后|之后再|后再看|后再)", note)
    if m:
        days = int(m.group(1))
        target = (now + timedelta(days=days)).replace(hour=9, minute=0, second=0, microsecond=0)
        return _scheduled_draft(target.isoformat(), note)
    m = re.search(r"(\d+)\s*小时(?:后|之后再|后再看|后再)", note)
    if m and ("提醒" in note or "再看" in note or "复盘" in note):
        hours = int(m.group(1))
        target = (now + timedelta(hours=hours)).replace(second=0, microsecond=0)
        return _scheduled_draft(target.isoformat(), note)
    return None


def parse_note_to_reminder_drafts(
    note: str,
    *,
    default_change_window_hours: float = 2.0,
) -> list[ParsedReminderDraft]:
    text = (note or "").strip()
    if not text:
        return []

    drafts: list[ParsedReminderDraft] = []
    seen: set[str] = set()

    def add(draft: ParsedReminderDraft | None) -> None:
        if draft is None:
            return
        key = draft.label + "|" + str(sorted(draft.condition.items()))
        if key in seen:
            return
        seen.add(key)
        drafts.append(draft)

    add(_parse_price(text))
    add(_parse_cohort_change(text, default_change_window_hours))
    add(_parse_holders_change(text, default_change_window_hours))
    add(_parse_futures_listed(text))
    add(_parse_scheduled(text))
    return drafts


def format_condition_summary(condition: dict[str, Any]) -> str:
    kind = condition.get("kind")
    if kind == KIND_PRICE:
        op = "<=" if condition.get("operator") == "lte" else ">="
        return f"价格 {op} {condition.get('threshold')}"
    if kind == KIND_METRIC_CHANGE:
        metric = METRIC_LABELS.get(condition.get("metric", ""), condition.get("metric"))
        window = int(condition.get("window_minutes", 120))
        hours = max(1, window // 60)
        operator = condition.get("operator")
        threshold = condition.get("threshold")
        if operator == OP_CHANGE_ABS_GTE:
            return f"{metric} {hours}小时变化 |Δ| ≥ {threshold}"
        op = "≤" if operator == OP_CHANGE_LTE else "≥"
        return f"{metric} {hours}小时变化 {op} {threshold}"
    if kind == KIND_SCHEDULED:
        return f"定时 {condition.get('scheduled_at', '')[:16]}"
    if kind == KIND_FUTURES_LISTED:
        return "上合约（Binance Futures）"
    return str(condition)

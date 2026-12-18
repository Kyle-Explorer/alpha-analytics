from __future__ import annotations


def pct_change(old: float | None, new: float | None) -> float | None:
    """Percent change from old to new; uses abs(old) as denominator when old != 0."""
    if old is None or new is None or old == 0:
        return None
    return ((new - old) / abs(old)) * 100.0

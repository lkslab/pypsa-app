"""A small 5-field cron parser in UTC, with a next-fire search.

Fields are minute, hour, day of month, month and day of week (0-6, 7 is
Sunday). Each takes `*`, lists, ranges, `*/n` and `a-b/n`. When both day fields
are restricted a day matches if either does (the Vixie rule).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import NamedTuple

_LIMITS = (("minute", 0, 59), ("hour", 0, 23), ("day", 1, 31), ("month", 1, 12))
_DOW = ("day of week", 0, 7)
_MAX_YEARS = 8  # covers a leap day that falls on a skipped century year


class Cron(NamedTuple):
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 = Sunday
    days_any: bool
    weekdays_any: bool


def _number(text: str, name: str, low: int, high: int) -> int:
    if not text.isascii() or not text.isdigit():
        msg = f"cron {name}: {text!r} is not a number"
        raise ValueError(msg)
    value = int(text)
    if not low <= value <= high:
        msg = f"cron {name}: {value} is outside {low}-{high}"
        raise ValueError(msg)
    return value


def _field(text: str, name: str, low: int, high: int) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        base, slash, step_text = part.partition("/")
        step = 1
        if slash:
            step = _number(step_text, name, 1, high)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            first, _, last = base.partition("-")
            start = _number(first, name, low, high)
            end = _number(last, name, low, high)
            if start > end:
                msg = f"cron {name}: range {base!r} is backwards"
                raise ValueError(msg)
        else:
            start = _number(base, name, low, high)
            if slash:
                msg = f"cron {name}: a step needs * or a range, not {base!r}"
                raise ValueError(msg)
            end = start
        values.update(range(start, end + 1, step))
    return frozenset(values)


def parse_cron(expr: str) -> Cron:
    """Raises ValueError for anything but a valid 5-field expression."""
    parts = expr.split()
    if len(parts) != 5:  # noqa: PLR2004
        msg = f"cron needs 5 fields, got {len(parts)}"
        raise ValueError(msg)
    minutes, hours, days, months = (
        _field(text, name, low, high)
        for text, (name, low, high) in zip(parts[:4], _LIMITS, strict=True)
    )
    weekdays = frozenset(v % 7 for v in _field(parts[4], *_DOW))
    return Cron(
        minutes,
        hours,
        days,
        months,
        weekdays,
        days_any=parts[2].startswith("*"),
        weekdays_any=parts[4].startswith("*"),
    )


def _day_matches(cron: Cron, day: datetime) -> bool:
    if day.month not in cron.months:
        return False
    by_day = day.day in cron.days
    by_weekday = (day.weekday() + 1) % 7 in cron.weekdays
    if cron.days_any or cron.weekdays_any:
        return (by_day or cron.days_any) and (by_weekday or cron.weekdays_any)
    return by_day or by_weekday


def next_fire(cron: Cron, after: datetime) -> datetime:
    """The first fire time strictly after `after`, skipping whole days and hours."""
    after = after.astimezone(UTC) if after.tzinfo else after.replace(tzinfo=UTC)
    start = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    day = start.replace(hour=0, minute=0)
    limit = day + timedelta(days=366 * _MAX_YEARS)
    while day < limit:
        if _day_matches(cron, day):
            for hour in sorted(cron.hours):
                if day.replace(hour=hour, minute=59) < start:
                    continue
                for minute in sorted(cron.minutes):
                    fire = day.replace(hour=hour, minute=minute)
                    if fire >= start:
                        return fire
        day += timedelta(days=1)
    msg = "cron expression never fires"
    raise ValueError(msg)

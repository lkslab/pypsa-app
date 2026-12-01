from datetime import UTC, datetime

import pytest

from testbench.cron import next_fire, parse_cron


def at(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_daily_fires_next_day_after_the_slot() -> None:
    cron = parse_cron("0 2 * * *")
    assert next_fire(cron, at(2026, 3, 1, 2, 0)) == at(2026, 3, 2, 2, 0)
    assert next_fire(cron, at(2026, 3, 1, 1, 59, 30)) == at(2026, 3, 1, 2, 0)


def test_lists_ranges_and_steps() -> None:
    cron = parse_cron("0,30 8-10/2 * * *")
    assert next_fire(cron, at(2026, 3, 1, 8, 0)) == at(2026, 3, 1, 8, 30)
    assert next_fire(cron, at(2026, 3, 1, 8, 30)) == at(2026, 3, 1, 10, 0)
    assert next_fire(parse_cron("*/20 * * * *"), at(2026, 3, 1, 0, 20)) == at(
        2026, 3, 1, 0, 40
    )


def test_day_of_week_seven_is_sunday() -> None:
    sunday = at(2026, 3, 1)  # a Sunday
    assert sunday.weekday() == 6
    assert next_fire(parse_cron("0 3 * * 7"), sunday) == at(2026, 3, 1, 3, 0)
    assert next_fire(parse_cron("0 3 * * 0"), sunday) == at(2026, 3, 1, 3, 0)


def test_dom_and_dow_follow_the_or_rule() -> None:
    cron = parse_cron("0 0 15 * 1")  # the 15th or a Monday
    # 2026-03-02 is a Monday, before the 15th
    assert next_fire(cron, at(2026, 3, 1, 12)) == at(2026, 3, 2)
    # 2026-03-15 is a Sunday, matched by day of month
    assert next_fire(cron, at(2026, 3, 14, 12)) == at(2026, 3, 15)


def test_only_dom_restricted_ignores_weekday() -> None:
    assert next_fire(parse_cron("0 0 31 * *"), at(2026, 2, 1)) == at(2026, 3, 31)


def test_leap_day_search_skips_years() -> None:
    assert next_fire(parse_cron("0 0 29 2 *"), at(2026, 1, 1)) == at(2028, 2, 29)


@pytest.mark.parametrize(
    "expr",
    [
        "* * * *",
        "* * * * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "* * * * 8",
        "a * * * *",
        "5-1 * * * *",
        "*/0 * * * *",
        "1/5 * * * *",
        "",
        "1,,2 * * * *",
    ],
)
def test_invalid_expressions_raise(expr: str) -> None:
    with pytest.raises(ValueError, match="cron"):
        parse_cron(expr)

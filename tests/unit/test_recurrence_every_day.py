"""Daily rules are weekly rules on every day (D99–D104)."""

from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from sidequest.bot.options import daily_rule, edited_rule, weekly_rule
from sidequest.core.enums import Weekday
from sidequest.core.errors import InvalidRule
from sidequest.core.recurrence import (
    ALL_DAYS,
    WeeklyRule,
    describe,
    every_day,
    from_json,
    next_occurrence,
    to_json,
)

UTC_ZONE = ZoneInfo("UTC")
AMS = ZoneInfo("Europe/Amsterdam")
ALL_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
SIX_DAYS = [d for d in ALL_WEEKDAYS if d != "sun"]


# --- every_day ---------------------------------------------------------------------------


def test_every_day_is_a_weekly_rule_on_all_seven_days() -> None:
    rule = every_day(["20:00", "08:00"])
    assert rule == WeeklyRule(weekdays=ALL_WEEKDAYS, times=["08:00", "20:00"])
    assert isinstance(rule, WeeklyRule)
    assert rule.weekdays == ALL_DAYS
    assert rule.times == (time(8), time(20))


def test_every_day_keeps_start_end_and_suspensions() -> None:
    rule = every_day(
        ["08:00"],
        start=date(2026, 11, 16),
        end=date(2026, 12, 16),
        suspended=[{"start": "2026-11-20", "end": "2026-11-22"}],
    )
    assert rule.start == date(2026, 11, 16)
    assert rule.end == date(2026, 12, 16)
    assert [(r.start, r.end) for r in rule.suspended] == [(date(2026, 11, 20), date(2026, 11, 22))]


# --- legacy daily payloads (D103) --------------------------------------------------------

LEGACY_PAYLOADS = [
    pytest.param(
        {"type": "daily", "times": ["08:00"]},
        {"type": "weekly", "weekdays": ALL_WEEKDAYS, "times": ["08:00"]},
        id="legacy-daily",
    ),
    pytest.param(
        {
            "type": "daily",
            "times": ["08:00"],
            "start": "2026-11-16",
            "end": "2026-12-16",
            "suspended": [{"start": "2026-11-20", "end": "2026-11-22"}],
        },
        {
            "type": "weekly",
            "weekdays": ALL_WEEKDAYS,
            "times": ["08:00"],
            "start": "2026-11-16",
            "end": "2026-12-16",
            "suspended": [{"start": "2026-11-20", "end": "2026-11-22"}],
        },
        id="legacy-daily-with-start-end-and-suspension",
    ),
]


@pytest.mark.parametrize(("legacy", "weekly_shape"), LEGACY_PAYLOADS)
def test_legacy_daily_reads_as_every_day(
    legacy: dict[str, Any], weekly_shape: dict[str, Any]
) -> None:
    rule = from_json(legacy)
    assert rule == from_json(weekly_shape)
    assert to_json(rule) == weekly_shape


def test_legacy_daily_equals_every_day() -> None:
    assert from_json({"type": "daily", "times": ["08:00"]}) == every_day(["08:00"])


def test_legacy_daily_with_start_end_and_suspension_equals_every_day() -> None:
    legacy = {
        "type": "daily",
        "times": ["08:00"],
        "start": "2026-11-16",
        "end": "2026-12-16",
        "suspended": [{"start": "2026-11-20", "end": "2026-11-22"}],
    }
    expected = every_day(
        ["08:00"],
        start=date(2026, 11, 16),
        end=date(2026, 12, 16),
        suspended=[{"start": "2026-11-20", "end": "2026-11-22"}],
    )
    assert from_json(legacy) == expected


def test_legacy_daily_with_empty_times_is_invalid() -> None:
    with pytest.raises(InvalidRule):
        from_json({"type": "daily", "times": []})


# --- describe (D102) ---------------------------------------------------------------------

DESCRIBE_CASES = [
    pytest.param(
        every_day(["08:00"]),
        UTC_ZONE,
        "Every day at 08:00 (UTC)",
        id="one-time",
    ),
    pytest.param(
        every_day(["08:00", "20:00"]),
        UTC_ZONE,
        "Every day at 08:00 and 20:00 (UTC)",
        id="two-times",
    ),
    pytest.param(
        every_day(["08:00"]),
        AMS,
        "Every day at 08:00 (Europe/Amsterdam)",
        id="amsterdam-zone",
    ),
    pytest.param(
        every_day(["08:00"], end=date(2026, 11, 18)),
        UTC_ZONE,
        "Every day at 08:00 (UTC), until 18-11-2026",
        id="with-end",
    ),
    pytest.param(
        WeeklyRule(
            weekdays=ALL_WEEKDAYS,
            times=["08:00"],
            every=2,
            start=date(2026, 11, 16),
        ),
        UTC_ZONE,
        "Every 2 weeks, every day at 08:00 (UTC), from 16-11-2026",
        id="every-two-weeks-with-start",
    ),
    pytest.param(
        WeeklyRule(weekdays=SIX_DAYS, times=["08:00"]),
        UTC_ZONE,
        "Every Monday, Tuesday, Wednesday, Thursday, Friday and Saturday at 08:00 (UTC)",
        id="six-days-lists-days",
    ),
    pytest.param(
        WeeklyRule(
            weekdays=ALL_WEEKDAYS,
            times=[],
            day_times={
                "mon": ["08:00"],
                "tue": ["08:00"],
                "wed": ["08:00"],
                "thu": ["08:00"],
                "fri": ["08:00"],
                "sat": ["10:00"],
                "sun": ["10:00"],
            },
        ),
        UTC_ZONE,
        "Every Monday, Tuesday, Wednesday, Thursday and Friday at 08:00 "
        "and Saturday and Sunday at 10:00 (UTC)",
        id="all-seven-days-different-times-grouped",
    ),
]


@pytest.mark.parametrize(("rule", "tz", "expected"), DESCRIBE_CASES)
def test_describe_every_day(rule: WeeklyRule, tz: ZoneInfo, expected: str) -> None:
    assert describe(rule, tz) == expected


def test_describe_hides_start_once_it_has_passed() -> None:
    rule = WeeklyRule(weekdays=ALL_WEEKDAYS, times=["08:00"], every=2, start=date(2026, 11, 16))
    assert describe(rule, UTC_ZONE, today=date(2026, 11, 17)) == (
        "Every 2 weeks, every day at 08:00 (UTC)"
    )


def test_day_times_covering_all_seven_days_never_says_every_day() -> None:
    rule = WeeklyRule(
        weekdays=ALL_WEEKDAYS,
        times=[],
        day_times={day: ["08:00"] if day != "sun" else ["09:00"] for day in ALL_WEEKDAYS},
    )
    assert "Every day" not in describe(rule, UTC_ZONE)


# --- next_occurrence ---------------------------------------------------------------------

NEXT_CASES = [
    pytest.param(
        datetime(2026, 11, 17, 9, 0, tzinfo=UTC),
        datetime(2026, 11, 18, 8, 0, tzinfo=UTC),
        id="after-todays-time-rolls-to-tomorrow",
    ),
    pytest.param(
        datetime(2026, 11, 17, 7, 0, tzinfo=UTC),
        datetime(2026, 11, 17, 8, 0, tzinfo=UTC),
        id="before-todays-time-is-today",
    ),
]


@pytest.mark.parametrize(("after", "expected"), NEXT_CASES)
def test_next_occurrence_every_day(after: datetime, expected: datetime) -> None:
    assert next_occurrence(every_day(["08:00"]), UTC_ZONE, after) == expected


# --- options (D101, D104) ----------------------------------------------------------------


def test_daily_rule_is_weekly_rule_for_all_days() -> None:
    assert daily_rule("08:00") == weekly_rule("all", "08:00")


def test_edited_every_day_rule_can_change_days() -> None:
    rule = edited_rule(daily_rule("08:00"), days="weekdays")
    assert isinstance(rule, WeeklyRule)
    assert rule.weekdays == (
        Weekday.MON,
        Weekday.TUE,
        Weekday.WED,
        Weekday.THU,
        Weekday.FRI,
    )
    assert rule.times == (time(8),)


def test_edited_every_day_rule_can_set_every() -> None:
    rule = edited_rule(daily_rule("08:00"), every=2)
    assert isinstance(rule, WeeklyRule)
    assert rule.every == 2


def test_edited_every_day_rule_keeps_all_days_when_times_change() -> None:
    rule = edited_rule(daily_rule("08:00"), times="09:00")
    assert isinstance(rule, WeeklyRule)
    assert rule.weekdays == ALL_DAYS
    assert rule.times == (time(9),)

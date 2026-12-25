"""Tests for reading the days a message names."""

from datetime import date, timedelta

import pytest

from volleyflow.assistant.days import Days, how_soon, read_days

TODAY = date(2031, 8, 14)
"""A Thursday."""


def _day(text: str, today: date = TODAY) -> date | None:
    """The one day the text names, or None if it names none."""
    found, _ = read_days(text, today)
    if not found:
        return None
    [days] = found
    assert days.first == days.last
    return days.first


def test_days_are_named_the_way_people_say_them() -> None:
    # The week turns after three more days.
    said = {
        ahead: how_soon(TODAY + timedelta(days=ahead), TODAY)
        for ahead in (0, 1, 2, 3, 4, 10, 11, 17, 18, 25)
    }

    assert said == {
        0: "今天",
        1: "明天",
        2: "後天",
        3: "本週日",
        4: "下週一",
        10: "下週日",
        11: "下下週一",
        17: "下下週日",
        18: "3 週後",
        25: "4 週後",
    }


@pytest.mark.parametrize("ahead", range(18))
def test_every_day_named_that_way_is_read_back_as_the_same_day(ahead: int) -> None:
    day = TODAY + timedelta(days=ahead)

    assert _day(how_soon(day, TODAY)) == day


@pytest.mark.parametrize(
    "text",
    [
        "8/26",
        "8 / 26",
        "08/26",
        "8/26(二)",
        "8/26 (週二)",
        "8月26日",
        "8 月 26 號",
        "八月二十六日",
        "八月廿六",
        "2031/8/26",
        "2031-08-26",
        "2031 年 8 月 26 日",
        "26號",
        "二十六號",
        "下下週二",
        "下下禮拜二",
        "下下周2",
    ],
)
def test_one_day_can_be_written_many_ways(text: str) -> None:
    found, rest = read_days(f"我 {text} 請假", TODAY)

    assert found == [Days(date(2031, 8, 26), date(2031, 8, 26))]
    assert rest.split() == ["我", "請假"]


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("週二", date(2031, 8, 19)),
        ("星期四", date(2031, 8, 14)),
        ("禮拜天", date(2031, 8, 17)),
        ("這禮拜二", date(2031, 8, 12)),
        ("上週二", date(2031, 8, 5)),
        ("下個禮拜二", date(2031, 8, 19)),
        ("今晚", date(2031, 8, 14)),
        ("明日", date(2031, 8, 15)),
        ("大後天", date(2031, 8, 17)),
        ("十號", date(2031, 9, 10)),
    ],
)
def test_a_day_is_counted_from_today(text: str, day: date) -> None:
    assert _day(text) == day


def test_a_date_with_no_year_is_the_closest_one() -> None:
    christmas = date(2031, 12, 25)

    assert _day("1/5", christmas) == date(2032, 1, 5)
    assert _day("12/20", christmas) == date(2031, 12, 20)


def test_a_week_with_no_weekday_is_the_whole_week() -> None:
    found, rest = read_days("這週不去，下週去", TODAY)

    assert found == [
        Days(date(2031, 8, 11), date(2031, 8, 17)),
        Days(date(2031, 8, 18), date(2031, 8, 24)),
    ]
    assert rest.split() == ["不去，", "去"]


@pytest.mark.parametrize(
    "text",
    ["8/19 跟下下週二都不行", "19跟26都請假", "19、26兩場都報名", "19 號和 26 號"],
)
def test_every_day_is_found_when_there_are_several(text: str) -> None:
    found, _ = read_days(text, TODAY)

    assert [days.first for days in found] == [date(2031, 8, 19), date(2031, 8, 26)]


@pytest.mark.parametrize(
    "text",
    [
        "請假",
        "每週二都有打嗎",
        "13/40",
        "2/30",
        "欠 1200",
        "還有 6 個名額",
        "一二月",
        "最近三場",
    ],
)
def test_what_is_not_a_day_is_left_alone(text: str) -> None:
    assert read_days(text, TODAY) == ([], text)


def test_a_weekday_is_not_seen_where_two_words_meet() -> None:
    found, _ = read_days("下週一起去嗎", TODAY)

    assert found == [Days(date(2031, 8, 18), date(2031, 8, 24))]

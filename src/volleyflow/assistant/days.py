"""The days a message names, and what a day is called.

Dates have fixed rules, so they are worked out here rather than guessed by
a model. Weeks run from Monday, the way people say 下週二.
"""

import re
from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

WEEKDAYS = "一二三四五六日"
_DIGITS = "一二三四五六七八九"


@dataclass(frozen=True)
class Days:
    """A day, or a whole week, from first to last."""

    first: date
    last: date

    def __contains__(self, day: date) -> bool:
        return self.first <= day <= self.last


def how_soon(day: date, today: date) -> str:
    """The day as people say it, counting weeks from Monday, so that a
    model has no calendar arithmetic to do.
    """
    days = (day - today).days
    if days <= 2:
        return ("今天", "明天", "後天")[days]
    weeks = (days + today.weekday()) // 7
    if weeks > 2:
        return f"{weeks} 週後"
    return ("本週", "下週", "下下週")[weeks] + WEEKDAYS[day.weekday()]


def read_days(text: str, today: date) -> tuple[list[Days], str]:
    """Every day the text names, and the text without them. The text has to
    be in Unicode's NFKC form, where full-width digits are plain ones.
    """
    found: list[Days] = []
    for pattern, reads in _WAYS_TO_SAY_A_DAY:
        text = pattern.sub(_taken_into(found, reads, today), text)
    return found, text


type _Reads = Callable[[re.Match[str], date], Days | None]


def _taken_into(
    found: list[Days], reads: _Reads, today: date
) -> Callable[[re.Match[str]], str]:
    def take(match: re.Match[str]) -> str:
        days = reads(match, today)
        if days is None:
            return match[0]
        found.append(days)
        return " "

    return take


def _one(day: date) -> Days:
    return Days(day, day)


def _on_a_date(match: re.Match[str], today: date) -> Days | None:
    """With no year given, the one that brings the date closest to today:
    1/5 said in December is next month, 12/20 said on the 25th is past.
    """
    month, day = _number(match["month"]), _number(match["day"])
    years = [today.year - 1, today.year, today.year + 1]
    if match["year"]:
        years = [int(match["year"])]
    dates = [
        date(year, month, day)
        for year in years
        if 1 <= month <= 12 and 1 <= day <= monthrange(year, month)[1]
    ]
    if not dates:
        return None
    return _one(min(dates, key=lambda each: abs(each - today)))


def _on_a_day_of_the_month(match: re.Match[str], today: date) -> Days | None:
    """The next one there is."""
    wanted = _number(match["day"])
    for ahead in range(62):
        if (day := today + timedelta(days=ahead)).day == wanted:
            return _one(day)
    return None


def _on_a_weekday(match: re.Match[str], today: date) -> Days:
    """本週二 may be past; 週二 on its own is the next one."""
    said = match["weekday"].replace("天", "日")
    weekday = int(said) - 1 if said.isdecimal() else WEEKDAYS.index(said)
    if match["week"] is None:
        return _one(today + timedelta(days=(weekday - today.weekday()) % 7))
    return _one(_monday(match["week"], today) + timedelta(days=weekday))


def _in_a_week(match: re.Match[str], today: date) -> Days:
    monday = _monday(match["week"], today)
    return Days(monday, monday + timedelta(days=6))


def _soon(match: re.Match[str], today: date) -> Days:
    ahead = {"今": 0, "明": 1, "後": 2, "大": 3}[match[0][0]]
    return _one(today + timedelta(days=ahead))


def _monday(week: str, today: date) -> date:
    weeks = week.count("下") - week.count("上")
    return today + timedelta(days=7 * weeks - today.weekday())


def _number(said: str) -> int:
    """Up to 99, in digits or in Chinese: 26, 二十六, 廿六. Zero, which no
    date has, for anything else.
    """
    if said.isdecimal():
        return int(said)
    match = re.fullmatch(
        rf"([{_DIGITS}]?)(十?)([{_DIGITS}]?)", said.replace("廿", "二十")
    )
    if match is None or (match[1] and match[3] and not match[2]):
        return 0
    before, ten, after = match.groups()
    if not ten:
        return _DIGITS.index(before or after) + 1
    tens = _DIGITS.index(before) + 1 if before else 1
    return tens * 10 + (_DIGITS.index(after) + 1 if after else 0)


_NUMBER = r"(?:\d{1,2}|[一二三四五六七八九十廿]{1,3})"
_WEEK = r"(?:個)?(?:週|周|星期|禮拜)"
_WAYS_TO_SAY_A_DAY: list[tuple[re.Pattern[str], _Reads]] = [
    (
        re.compile(r"(?P<year>\d{4})-(?P<month>\d\d)-(?P<day>\d\d)(?!\d)"),
        _on_a_date,
    ),
    (
        re.compile(
            rf"(?<!\d)(?:(?P<year>\d{{4}})\s*[/年]\s*)?"
            rf"(?P<month>{_NUMBER})\s*[/月]\s*(?P<day>{_NUMBER})(?!\d)\s*[日號]?"
            rf"(?:\s*\((?:週|周|星期)?[{WEEKDAYS}]\))?"
        ),
        _on_a_date,
    ),
    (re.compile(rf"(?<!\d)(?P<day>{_NUMBER})\s*號"), _on_a_day_of_the_month),
    (
        # 19跟26都請假, 19、26兩場: a number alone is a day only in such a pair.
        re.compile(
            r"(?<![\d+\-])(?P<day>\d{1,2})"
            r"(?=\s*[跟和、,]\s*\d{1,2}\s*(?:都|兩場)|\s*(?:都|兩場))"
        ),
        _on_a_day_of_the_month,
    ),
    (
        # Not 每週二, which is no one day, nor the 週一 in 下週一起去.
        re.compile(
            rf"(?<!每)(?P<week>[下上]+|這|本)?{_WEEK}"
            r"(?P<weekday>[一二三四五六日天]|[1-6](?!\d))(?![次場個起氣])"
        ),
        _on_a_weekday,
    ),
    (re.compile(rf"(?P<week>[下上]+|這|本){_WEEK}"), _in_a_week),
    (re.compile("大後天|[今明後](?:天|晚|日)"), _soon),
]

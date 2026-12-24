"""Tests for the assistant's replies, set up through the API the app uses."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.api.conftest import client as client
from tests.api.factories import (
    auth_headers,
    create_club,
    identify,
    join_club,
    start_season,
)
from tests.notify.test_reminders import _width
from volleyflow.api.invites import invite_token
from volleyflow.api.routes._people import _today_in_taiwan
from volleyflow.assistant.replies import (
    help_reply,
    no_club_reply,
    replies_to_member,
    unavailable_reply,
)
from volleyflow.assistant.topics import Topic
from volleyflow.notify import reminders


@pytest.fixture(autouse=True)
def _links(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reminders, "APP_URL", "https://liff.line.me/app")
    monkeypatch.setattr(reminders, "LEDGER_URL", "https://liff.line.me/ledger")


def _member(client: TestClient, club: dict[str, Any], name: str) -> dict[str, Any]:
    person = identify(client, name)
    join_club(client, club["id"], auth_headers(person["token"]))
    return person


def _balance_in_the_app(
    client: TestClient, person: dict[str, Any], club_id: int
) -> str:
    clubs = client.get(
        f"/players/{person['id']}/clubs", headers=auth_headers(person["token"])
    ).json()
    return next(str(c["balance"]) for c in clubs if c["id"] == club_id)


def test_a_member_is_told_where_they_stand_in_each_coming_game(
    client: TestClient, db_session: Session
) -> None:
    club = create_club(client, "週二排球")
    member = _member(client, club, "小明")
    season = start_season(
        client,
        club_id=club["id"],
        member_names=["小明"],
        game_dates=["2031-08-19", "2031-08-26", "2031-09-02", "2031-09-09"],
        game_start_time="20:00",
        game_end_time="22:00",
    )
    _, away, covered, off = (game["id"] for game in season["games"])
    client.patch(f"/games/{away}", json={"start_time": "19:30", "end_time": "21:30"})
    client.post("/absences", json={"player_name": "小明", "game_id": away})
    client.post(
        "/absences",
        json={
            "player_name": "小明",
            "game_id": covered,
            "substitute": {"player_name": "阿華"},
        },
    )
    assert client.post(f"/games/{off}/cancel", json={"refunded": True}).is_success

    [reply] = replies_to_member(db_session, member["id"], Topic.GAMES)

    assert reply.splitlines() == [
        "【週二排球】您的場次",
        "",
        "8/19（二）20:00",
        "預計出席",
        "",
        "8/26（二）19:30",
        "已請假",
        "",
        "9/2（二）20:00",
        "已請假，已有代打",
        "",
        "9/9（二）20:00",
        "本場已取消",
        "",
        "僅供查詢，",
        "未變更任何紀錄。",
        "",
        "場次與報名：",
        "https://liff.line.me/app",
    ]


def test_a_drop_in_is_told_whether_they_are_playing_or_where_they_queue(
    client: TestClient, db_session: Session
) -> None:
    club = create_club(client)
    guest = _member(client, club, "臨打")
    season = start_season(
        client,
        club_id=club["id"],
        capacity=3,
        minimum_roster=1,
        game_dates=["2031-08-19", "2031-08-26", "2031-09-02"],
    )
    playing, queued, _ = (game["id"] for game in season["games"])
    client.post("/drop-ins", json={"player_name": "臨打", "game_id": playing})
    for name in ("先到", "排第一", "臨打", "排第三"):
        client.post("/drop-ins", json={"player_name": name, "game_id": queued})

    [reply] = replies_to_member(db_session, guest["id"], Topic.GAMES)

    assert [
        line for line in reply.splitlines() if "報名" in line or "候補" in line
    ] == [
        "已報名",
        "候補第 2 順位",
        "尚未報名",
        "場次與報名：",
    ]


def test_only_games_from_today_on_are_listed_and_only_the_next_four(
    client: TestClient, db_session: Session
) -> None:
    club = create_club(client)
    member = _member(client, club, "小明")
    today = _today_in_taiwan()
    dates = [today + timedelta(days=n) for n in (-7, 0, 7, 14, 21, 28)]
    start_season(
        client,
        club_id=club["id"],
        member_names=["小明"],
        game_dates=[day.isoformat() for day in dates],
    )

    [reply] = replies_to_member(db_session, member["id"], Topic.GAMES)

    listed = [
        line for line in reply.splitlines() if "/" in line and "https" not in line
    ]
    assert [line.split("（")[0] for line in listed] == [
        f"{day.month}/{day.day}" for day in dates[1:5]
    ]


def test_a_club_with_nothing_coming_up_says_so(
    client: TestClient, db_session: Session
) -> None:
    member = _member(client, create_club(client), "小明")

    [reply] = replies_to_member(db_session, member["id"], Topic.GAMES)

    assert "目前無未來場次。" in reply.splitlines()


def test_the_balance_is_the_figure_the_app_shows(
    client: TestClient, db_session: Session
) -> None:
    club = create_club(client, "週二排球")
    member = _member(client, club, "小明")
    season = start_season(
        client,
        club_id=club["id"],
        total_venue_cost="3600",
        capacity=18,
        member_names=["小明"],
    )
    payments = f"/clubs/{club['id']}/players/{member['id']}/payments"

    told = []
    for paid in (None, "200", "57"):
        if paid is not None:
            client.post(payments, json={"amount": paid, "season_id": season["id"]})
        [reply] = replies_to_member(db_session, member["id"], Topic.BALANCE)
        told.append(
            (reply.splitlines()[2], _balance_in_the_app(client, member, club["id"]))
        )

    assert told == [
        ("應繳金額：$200", "-200"),
        ("目前已結清。", "0"),
        ("餘額：$57", "57"),
    ]
    assert reply.splitlines()[-1] == f"https://liff.line.me/ledger?club={club['id']}"


def test_each_club_answers_for_itself_and_a_pending_one_does_not(
    client: TestClient, db_session: Session
) -> None:
    first = create_club(client, "第一隊")
    member = _member(client, first, "小明")
    start_season(client, club_id=first["id"], member_names=["小明"], capacity=5)
    second = create_club(client, "第二隊")
    join_club(client, second["id"], auth_headers(member["token"]))
    third = create_club(client, "第三隊")
    client.post(
        f"/clubs/{third['id']}/join",
        json={"invite": invite_token(third["id"])},
        headers=auth_headers(member["token"]),
    )

    replies = replies_to_member(db_session, member["id"], Topic.BALANCE)

    assert [reply.splitlines()[0] for reply in replies] == [
        "【第一隊】您的帳務",
        "【第二隊】您的帳務",
    ]
    assert "應繳金額：$2000" in replies[0]
    assert "目前已結清。" in replies[1]


def test_somebody_with_no_club_is_told_how_to_join_one(
    client: TestClient, db_session: Session
) -> None:
    stranger = identify(client, "路人")

    for topic in (Topic.GAMES, Topic.BALANCE):
        assert replies_to_member(db_session, stranger["id"], topic) == [no_club_reply()]


def test_every_reply_is_the_readers_own_and_says_nothing_changed(
    client: TestClient, db_session: Session
) -> None:
    # A message misread as the wrong topic still gets one of these, so each
    # has to be true and harmless whatever was asked.
    club = create_club(client, "週二排球")
    member = _member(client, club, "小明")
    season = start_season(client, club_id=club["id"], member_names=["小明", "小華"])
    client.post(
        "/absences",
        json={
            "player_name": "小明",
            "game_id": season["games"][0]["id"],
            "substitute": {"player_name": "阿強"},
        },
    )

    for topic in (Topic.GAMES, Topic.BALANCE):
        [reply] = replies_to_member(db_session, member["id"], topic)
        assert "】您的" in reply.splitlines()[0]
        assert "僅供查詢，\n未變更任何紀錄。" in reply
        assert "小華" not in reply
        assert "阿強" not in reply


def test_no_line_is_long_enough_to_wrap_on_a_small_phone(
    client: TestClient, db_session: Session
) -> None:
    club = create_club(client, "週二排球")
    member = _member(client, club, "小明")
    start_season(
        client, club_id=club["id"], member_names=["小明"], game_start_time="20:00"
    )
    every = [help_reply(), no_club_reply(), unavailable_reply()]
    for topic in Topic:
        every += replies_to_member(db_session, member["id"], topic)

    too_long = [
        line
        for reply in every
        for line in reply.splitlines()
        if not line.startswith("https://") and _width(line) > 11
    ]

    assert too_long == []

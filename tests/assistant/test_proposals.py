"""Tests for carrying out what a member asked for, on trial and for real."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from tests.api.conftest import client as client
from tests.api.factories import (
    auth_headers,
    create_club,
    identify,
    join_club,
    start_season,
)
from volleyflow.assistant.proposals import (
    Button,
    Choices,
    HeldSession,
    Money,
    Move,
    Outcome,
    Plan,
    Reason,
    RefusedError,
    Step,
    carry_out,
    other_choices,
    settle,
)
from volleyflow.assistant.requests import Action, Asked, Which
from volleyflow.assistant.views import games_to_choose_from
from volleyflow.db.models import Base, ClubMemberRow, PlayerRow

DATES = ["2031-08-19", "2031-08-26"]


class Club:
    """A club of three fixed members and a member who is not one, with two
    games to come.
    """

    def __init__(
        self,
        client: TestClient,
        engine: Engine,
        name: str = "週二排球",
        dates: list[str] = DATES,
        people: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.client = client
        self.engine = engine
        self.id: int = create_club(client, name)["id"]
        self.organizer = {"Authorization": client.headers["Authorization"]}
        self.organizer_id = self._id_of_the_organizer()
        self.people = people or {
            name: identify(client, name)
            for name in ("王小明", "陳小華", "林大同", "臨打")
        }
        for person in self.people.values():
            join_club(client, self.id, auth_headers(person["token"]))
        started = start_season(
            client,
            club_id=self.id,
            member_names=["王小明", "陳小華", "林大同"],
            game_dates=dates,
            game_start_time="20:00",
            total_venue_cost="1800",
            minimum_roster=1,
            capacity=4,
        )
        self.season_id: int = started["id"]
        self.games: list[int] = [game["id"] for game in started["games"]]

    def _id_of_the_organizer(self) -> int:
        token = self.organizer["Authorization"].removeprefix("Bearer ")
        with Session(self.engine) as db:
            return db.query(PlayerRow).filter_by(line_user_id=token).one().id

    def organizer_asks(self, asked: Asked, *, keep: bool = False) -> Outcome:
        self.people["管理員"] = {"id": self.organizer_id}
        return self.asks("管理員", asked, keep=keep)

    def joins(self, name: str) -> dict[str, Any]:
        person = identify(self.client, name)
        join_club(self.client, self.id, auth_headers(person["token"]))
        return person

    def signs_up(self, *names: str, game: int = 0) -> None:
        for name in names:
            response = self.client.post(
                "/drop-ins",
                json={"player_name": name, "game_id": self.games[game]},
                headers=self.organizer,
            )
            assert response.status_code == 200, response.text

    def asks(self, name: str, asked: Asked, *, keep: bool = False) -> Outcome:
        with HeldSession(self.engine) as db:
            me = db.get_one(PlayerRow, self.people[name]["id"])
            plan = settle(db, me, asked, games_to_choose_from(db, me.id))
            assert isinstance(plan, Plan), plan
            outcome = carry_out(db, me, plan)
            if keep:
                db.keep()
        return outcome

    def is_asked(self, name: str, asked: Asked) -> Choices:
        """What the member is given to choose from."""
        with Session(self.engine) as db:
            me = db.get_one(PlayerRow, self.people[name]["id"])
            choices = settle(db, me, asked, games_to_choose_from(db, me.id))
        assert isinstance(choices, Choices), choices
        return choices

    def is_offered_instead(self, name: str, plan: Plan) -> list[int]:
        """The games behind 其他場次."""
        with Session(self.engine) as db:
            me = db.get_one(PlayerRow, self.people[name]["id"])
            others = other_choices(db, me, plan, games_to_choose_from(db, me.id))
        return [] if others is None else _games(others)

    def records(self) -> dict[str, list[Any]]:
        """Every row of every table."""
        with self.engine.connect() as connection:
            return {
                table: list(connection.execute(text(f"SELECT * FROM {table}")))  # noqa: S608
                for table in Base.metadata.tables
            }


def _games(choices: Choices) -> list[int]:
    return [plan.game_id for plan in choices.plans]


@pytest.fixture
def club(client: TestClient, sqlite_engine: Engine, db_session: Session) -> Club:
    return Club(client, sqlite_engine)


def test_taking_leave_says_who_takes_the_freed_place(club: Club) -> None:
    club.signs_up("訪客甲", "訪客乙")

    outcome = club.asks("王小明", Asked(Action.LEAVE))

    assert outcome == Outcome(
        Action.LEAVE,
        outcome.night,
        ((Move.AWAY, "王小明"), (Move.TAKES_FREED_PLACE, "訪客乙")),
        ((Money.REFUND_AT_SETTLEMENT, ""),),
    )
    assert (outcome.night.club, outcome.night.when) == ("週二排球", "8/19（二）20:00")


def test_a_leave_nobody_covers_is_refunded_only_if_somebody_does(club: Club) -> None:
    outcome = club.asks("王小明", Asked(Action.LEAVE, game=2))

    assert outcome.night.when == "8/26（二）20:00"
    assert outcome.moves == ((Move.AWAY, "王小明"),)
    assert outcome.money == ((Money.REFUND_IF_COVERED, ""),)


def test_naming_a_substitute_takes_leave_as_well(club: Club) -> None:
    club.signs_up("訪客甲", "訪客乙")

    outcome = club.asks("王小明", Asked(Action.SUBSTITUTE, substitute="訪客乙"))

    assert outcome.moves == ((Move.AWAY, "王小明"), (Move.STANDS_IN, "訪客乙"))
    assert outcome.money == ((Money.REFUND_AT_SETTLEMENT, ""),)


def test_a_leave_with_somebody_named_is_the_same_as_naming_a_substitute(
    club: Club,
) -> None:
    club.signs_up("訪客甲")

    outcome = club.asks("王小明", Asked(Action.LEAVE, game=2, substitute="訪客甲"))

    assert outcome.action is Action.SUBSTITUTE
    assert (Move.STANDS_IN, "訪客甲") in outcome.moves


def test_a_substitute_can_be_named_for_a_leave_already_taken(club: Club) -> None:
    # 訪客乙 has the freed place, and gives it up to whoever is named.
    club.signs_up("訪客甲", "訪客乙", "訪客丙")
    club.asks("王小明", Asked(Action.LEAVE), keep=True)

    outcome = club.asks("王小明", Asked(Action.SUBSTITUTE, substitute="訪客丙"))

    assert outcome.moves == (
        (Move.STANDS_IN, "訪客丙"),
        (Move.RETURNS_TO_QUEUE, "訪客乙"),
    )


def test_coming_back_says_who_goes_back_to_the_queue(club: Club) -> None:
    club.signs_up("訪客甲", "訪客乙")
    club.asks("王小明", Asked(Action.LEAVE), keep=True)

    outcome = club.asks("王小明", Asked(Action.CANCEL_LEAVE))

    assert outcome.moves == ((Move.BACK, "王小明"), (Move.RETURNS_TO_QUEUE, "訪客乙"))
    assert outcome.money == ((Money.REFUND_WITHDRAWN, ""),)


def test_coming_back_from_a_leave_nobody_covered_moves_no_money(club: Club) -> None:
    club.asks("王小明", Asked(Action.LEAVE, game=2), keep=True)

    # The leave is what says which game is meant.
    outcome = club.asks("王小明", Asked(Action.CANCEL_LEAVE))

    assert outcome.night.when == "8/26（二）20:00"
    assert (outcome.moves, outcome.money) == (((Move.BACK, "王小明"),), ())


def test_signing_up_says_who_plays_who_waits_and_what_it_costs(club: Club) -> None:
    club.signs_up("訪客甲", game=1)

    outcome = club.asks("臨打", Asked(Action.SIGN_UP, people=("訪客甲",)))

    assert outcome.moves == ((Move.PLAYS, "臨打"), (Move.QUEUES, "訪客甲"))
    # 1800 over two games and four places.
    assert outcome.money == ((Money.FEE_EACH, "225"), (Money.FEE_ONCE_PLAYING, "225"))


def test_a_fixed_member_can_sign_up_a_friend_without_themselves(club: Club) -> None:
    club.signs_up("訪客甲", game=1)

    outcome = club.asks(
        "王小明", Asked(Action.SIGN_UP, myself=False, people=("訪客甲",))
    )

    assert outcome.moves == ((Move.PLAYS, "訪客甲"),)


def test_cancelling_a_signup_takes_its_fee_off(club: Club) -> None:
    club.signs_up("臨打", "訪客甲", game=1)

    outcome = club.asks("臨打", Asked(Action.CANCEL_SIGNUP))

    assert outcome == Outcome(
        Action.CANCEL_SIGNUP,
        outcome.night,
        ((Move.LEAVES_COURT, "臨打"), (Move.TAKES_FREED_PLACE, "訪客甲")),
        ((Money.FEE_REMOVED, "225"),),
    )
    assert outcome.night.when == "8/26（二）20:00"


def test_a_place_freed_is_never_offered_to_somebody_leaving_too(club: Club) -> None:
    club.signs_up("訪客甲", game=1)
    club.asks("臨打", Asked(Action.SIGN_UP, people=("訪客甲",)), keep=True)

    outcome = club.asks("臨打", Asked(Action.CANCEL_SIGNUP, people=("訪客甲",)))

    assert outcome.moves == ((Move.LEAVES_COURT, "臨打"), (Move.LEAVES_QUEUE, "訪客甲"))
    assert outcome.money == ((Money.FEE_REMOVED, "225"),)


def test_a_substitute_taken_off_is_said_to_be_where_they_end_up(club: Club) -> None:
    club.signs_up("訪客甲", "訪客乙", "訪客丙")
    club.asks("王小明", Asked(Action.SUBSTITUTE, substitute="訪客丙"), keep=True)
    taken_off = Asked(Action.CANCEL_SIGNUP, myself=False, people=("訪客丙",))

    behind_somebody = club.asks("王小明", taken_off, keep=True)
    club.asks("王小明", Asked(Action.CANCEL_LEAVE), keep=True)
    club.asks("王小明", Asked(Action.SUBSTITUTE, substitute="訪客乙"), keep=True)
    first_in_line = club.asks(
        "王小明", Asked(Action.CANCEL_SIGNUP, myself=False, people=("訪客乙",))
    )

    assert behind_somebody.moves == (
        (Move.RETURNS_TO_QUEUE, "訪客丙"),
        (Move.TAKES_FREED_PLACE, "訪客乙"),
    )
    assert behind_somebody.money == ((Money.FEE_REMOVED, "225"),)
    assert (first_in_line.moves, first_in_line.money) == (
        ((Move.STAYS_ON, "訪客乙"),),
        (),
    )


@pytest.mark.parametrize(
    ("name", "asked"),
    [
        ("王小明", Asked(Action.LEAVE)),
        ("王小明", Asked(Action.SUBSTITUTE, substitute="訪客丙")),
        ("陳小華", Asked(Action.CANCEL_LEAVE)),
        ("臨打", Asked(Action.SIGN_UP)),
        ("訪客", Asked(Action.CANCEL_SIGNUP)),
    ],
    ids=["leave", "substitute", "cancel leave", "sign up", "cancel signup"],
)
def test_a_change_leaves_no_trace_until_it_is_kept(
    club: Club, name: str, asked: Asked
) -> None:
    club.people["訪客"] = club.joins("訪客")
    club.signs_up("訪客", "訪客乙", "訪客丙")
    club.asks("陳小華", Asked(Action.LEAVE), keep=True)
    before = club.records()

    tried = club.asks(name, asked)

    assert club.records() == before
    assert club.asks(name, asked, keep=True) == tried
    assert club.records() != before


@pytest.mark.parametrize(
    ("name", "asked", "reason"),
    [
        ("王小明", Asked(Action.LEAVE, people=("陳小華",)), "somebody_elses_leave"),
        ("王小明", Asked(Action.SUBSTITUTE), "substitute_unnamed"),
        ("王小明", Asked(Action.SIGN_UP), "fixed_already"),
        ("王小明", Asked(Action.CANCEL_LEAVE), "no_leave_ahead"),
        ("王小明", Asked(Action.CANCEL_LEAVE, game=1), "no_leave"),
        ("臨打", Asked(Action.LEAVE), "not_fixed"),
        ("臨打", Asked(Action.CANCEL_SIGNUP), "no_signup_ahead"),
        ("臨打", Asked(Action.LEAVE, game=Which.SEVERAL), "not_fixed"),
        ("臨打", Asked(Action.CANCEL_SIGNUP, game=1), "no_signup"),
        ("臨打", Asked(Action.SIGN_UP, people=("無此人",)), "nobody_by_that_name"),
        ("臨打", Asked(Action.SIGN_UP, people=("小",)), "several_by_that_name"),
    ],
)
def test_a_request_that_cannot_be_settled_says_which_part(
    club: Club, name: str, asked: Asked, reason: str
) -> None:
    with pytest.raises(RefusedError) as refused:
        club.asks(name, asked)

    assert refused.value.reason is Reason(reason)


def test_coming_or_not_means_what_it_can_for_whoever_says_it(club: Club) -> None:
    """不去了 and 我會去 are read as leave and a signup, whoever writes them."""
    club.signs_up("臨打", game=1)
    not_coming, coming = Asked(Action.LEAVE), Asked(Action.SIGN_UP)

    said = [
        club.asks("王小明", not_coming, keep=True),
        club.asks("王小明", coming, keep=True),
        club.asks("臨打", not_coming, keep=True),
        club.asks("臨打", coming),
    ]

    assert [(did.action, did.night.game_id) for did in said] == [
        (Action.LEAVE, club.games[0]),
        (Action.CANCEL_LEAVE, club.games[0]),
        # Nowhere on the first game's list, so the one they signed up for.
        (Action.CANCEL_SIGNUP, club.games[1]),
        (Action.SIGN_UP, club.games[0]),
    ]


def test_signing_up_a_friend_while_away_is_not_coming_back(club: Club) -> None:
    club.signs_up("訪客甲", game=1)
    club.asks("王小明", Asked(Action.LEAVE), keep=True)

    outcome = club.asks(
        "王小明", Asked(Action.SIGN_UP, game=1, myself=False, people=("訪客甲",))
    )

    assert outcome.action is Action.SIGN_UP
    assert outcome.moves == ((Move.PLAYS, "訪客甲"),)


@pytest.mark.parametrize("which", [Which.SEVERAL, Which.UNLISTED])
def test_a_date_that_is_not_one_game_is_the_members_to_choose(
    club: Club, which: Which
) -> None:
    before = club.is_asked("王小明", Asked(Action.LEAVE, game=which))
    club.asks("王小明", Asked(Action.LEAVE), keep=True)
    # A game already dealt with is no longer one of them.
    after = club.is_asked("王小明", Asked(Action.LEAVE, game=which))

    assert (before.why, _games(before)) == (which, club.games)
    assert _games(after) == club.games[1:]


def test_a_choice_carries_everything_else_the_message_said(club: Club) -> None:
    club.signs_up("訪客甲")
    asked = Asked(Action.LEAVE, game=Which.SEVERAL, substitute="訪客甲")

    choices = club.is_asked("王小明", asked)

    assert {plan.action for plan in choices.plans} == {Action.SUBSTITUTE}
    assert len({plan.substitute for plan in choices.plans} - {None}) == 1


def test_with_one_club_the_next_game_is_meant_and_the_others_can_be_chosen(
    club: Club,
) -> None:
    first, second = club.games
    outcome = club.asks("王小明", Asked(Action.LEAVE))
    others = club.is_offered_instead("王小明", Plan(Action.LEAVE, first))
    club.asks("王小明", Asked(Action.LEAVE, game=2), keep=True)

    assert outcome.night.game_id == first
    assert others == [second]
    assert club.is_offered_instead("王小明", Plan(Action.LEAVE, first)) == []


@pytest.fixture
def two_clubs(client: TestClient, club: Club) -> tuple[Club, Club]:
    """The same people in both, and both play on 8/26."""
    dates = ["2031-08-26", "2031-09-01"]
    return club, Club(client, club.engine, "砂潮球隊", dates, club.people)


def test_with_several_clubs_no_game_is_guessed(two_clubs: tuple[Club, Club]) -> None:
    club, other = two_clubs

    for action in (Action.LEAVE, Action.ROSTER):
        choices = club.is_asked("王小明", Asked(action))

        assert choices.why is Which.UNSAID
        # By date, whichever club they belong to.
        assert _games(choices) == [club.games[0], *_same_day(two_clubs), other.games[1]]


def test_a_day_two_clubs_play_on_is_asked_about(two_clubs: tuple[Club, Club]) -> None:
    club, _ = two_clubs

    choices = club.is_asked("王小明", Asked(Action.LEAVE, game=2))

    assert _games(choices) == _same_day(two_clubs)


def test_a_request_only_one_club_fits_is_about_that_club(
    two_clubs: tuple[Club, Club],
) -> None:
    club, other = two_clubs
    friend = Asked(Action.SIGN_UP, myself=False, people=("訪客甲",))
    club.signs_up("訪客甲")
    club.asks("王小明", Asked(Action.LEAVE, game=1), keep=True)

    back = club.asks("王小明", Asked(Action.CANCEL_LEAVE))
    signed_up = club.asks("王小明", replace(friend, game=2))

    assert back.night.game_id == club.games[0]
    # Both play that day, and only one of them knows 訪客甲.
    assert signed_up.night.game_id == club.games[1]
    assert other.games[0] in _same_day(two_clubs)


def _same_day(two_clubs: tuple[Club, Club]) -> list[int]:
    club, other = two_clubs
    return [club.games[1], other.games[0]]


def test_a_club_with_no_game_to_come_is_not_the_members_doing(
    client: TestClient, club: Club
) -> None:
    for game in club.games:
        client.post(f"/games/{game}/cancel", json={"refunded": True})

    for action in (Action.LEAVE, Action.SIGN_UP, Action.ROSTER):
        with pytest.raises(RefusedError) as refused:
            club.asks("王小明", Asked(action))

        assert refused.value.reason is Reason.NO_GAMES


# --- An organizer, for somebody else ------------------------------------


def _for(name: str, action: Action, **parts: Any) -> Asked:
    return Asked(action, myself=False, people=(name,), **parts)


def test_an_organizer_can_record_somebody_elses_leave_and_take_it_back(
    club: Club,
) -> None:
    club.signs_up("訪客甲", "訪客乙")

    away = club.organizer_asks(_for("小華", Action.LEAVE), keep=True)
    back = club.organizer_asks(_for("小華", Action.CANCEL_LEAVE), keep=True)

    assert (away.whose, away.night.game_id) == ("陳小華", club.games[0])
    assert away.moves == ((Move.AWAY, "陳小華"), (Move.TAKES_FREED_PLACE, "訪客乙"))
    assert (back.whose, back.action) == ("陳小華", Action.CANCEL_LEAVE)
    assert back.moves == ((Move.BACK, "陳小華"), (Move.RETURNS_TO_QUEUE, "訪客乙"))


def test_an_organizer_can_name_who_stands_in_for_somebody(club: Club) -> None:
    club.signs_up("訪客甲", game=1)

    outcome = club.organizer_asks(
        _for("陳小華", Action.SUBSTITUTE, game=1, substitute="訪客甲")
    )

    assert outcome.whose == "陳小華"
    assert outcome.moves == ((Move.AWAY, "陳小華"), (Move.STANDS_IN, "訪客甲"))


def test_somebody_not_coming_who_only_signed_up_has_their_signup_cancelled(
    club: Club,
) -> None:
    club.signs_up("訪客甲")

    outcome = club.organizer_asks(_for("訪客甲", Action.LEAVE))

    assert (outcome.action, outcome.whose) == (Action.CANCEL_SIGNUP, None)
    assert outcome.moves == ((Move.LEAVES_COURT, "訪客甲"),)


@pytest.mark.parametrize("action", [Action.LEAVE, Action.CANCEL_LEAVE])
def test_nobody_but_the_organizer_can_change_somebody_elses_leave(
    club: Club, action: Action
) -> None:
    club.organizer_asks(_for("陳小華", Action.LEAVE, game=2), keep=True)
    before = club.records()
    plan = Plan(action, club.games[1], (club.people["陳小華"]["id"],))

    with pytest.raises(RefusedError) as refused:
        club.asks("王小明", _for("陳小華", action))
    # Nor with a button that carries it: the app's own check is behind both.
    with HeldSession(club.engine) as db, pytest.raises(HTTPException) as forbidden:
        carry_out(db, db.get_one(PlayerRow, club.people["王小明"]["id"]), plan)

    assert refused.value.reason is Reason.SOMEBODY_ELSES_LEAVE
    assert forbidden.value.status_code == 403
    assert club.records() == before


def test_leave_is_taken_for_one_person_at_a_time(club: Club) -> None:
    for asked in (
        Asked(Action.LEAVE, myself=False, people=("王小明", "陳小華")),
        Asked(Action.LEAVE, myself=True, people=("陳小華",)),
    ):
        with pytest.raises(RefusedError) as refused:
            club.organizer_asks(asked)

        assert refused.value.reason is Reason.ONE_AT_A_TIME


def test_an_organizer_acts_only_in_the_clubs_they_organize(
    two_clubs: tuple[Club, Club],
) -> None:
    """The other club has the same people and another organizer."""
    club, other = two_clubs
    join_club(club.client, other.id, club.organizer, approve_as=other.organizer)

    away = club.organizer_asks(_for("陳小華", Action.LEAVE))
    others = club.is_offered_instead(
        "管理員", Plan(Action.LEAVE, club.games[0], (club.people["陳小華"]["id"],))
    )

    assert away.night.game_id == club.games[0]
    assert others == [club.games[1]]


# --- Names ---------------------------------------------------------------


def test_a_member_may_write_their_own_name(club: Club) -> None:
    asked = Asked(Action.LEAVE, myself=False, people=("小明",))

    assert club.asks("王小明", asked).moves == ((Move.AWAY, "王小明"),)


def test_a_name_may_be_part_of_one_when_nobody_else_shares_it(club: Club) -> None:
    club.signs_up("阿華", "阿華的朋友", game=1)

    whole = club.asks("臨打", Asked(Action.SIGN_UP, myself=False, people=("阿華",)))
    part = club.asks("臨打", Asked(Action.SIGN_UP, myself=False, people=("朋友",)))

    assert whole.moves == ((Move.PLAYS, "阿華"),)
    assert part.moves == ((Move.PLAYS, "阿華的朋友"),)


def test_nobody_can_be_signed_up_who_has_an_account_of_their_own(club: Club) -> None:
    club.people["另一人"] = club.joins("另一人")

    for asked in (
        Asked(Action.SIGN_UP, myself=False, people=("另一人",)),
        Asked(Action.SUBSTITUTE, substitute="另一人"),
    ):
        with pytest.raises(HTTPException, match="has their own account"):
            club.asks("王小明", asked)


def test_the_deadline_holds_everybody_for_themselves_the_organizer_too(
    client: TestClient, sqlite_engine: Engine, db_session: Session
) -> None:
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    club = Club(client, sqlite_engine)
    client.patch(f"/games/{club.games[0]}", json={"date": tomorrow.isoformat()})
    client.patch(f"/seasons/{club.season_id}", json={"change_deadline_hours": 240})
    membership = db_session.get_one(
        ClubMemberRow, {"club_id": club.id, "player_id": club.people["王小明"]["id"]}
    )
    membership.role = "organizer"
    db_session.commit()

    # The game past its deadline is still the one meant.
    with pytest.raises(RefusedError) as refused:
        club.asks("王小明", Asked(Action.LEAVE))
    # What somebody else has told the organizer can still be recorded.
    told = club.asks("王小明", _for("陳小華", Action.LEAVE))

    assert refused.value.reason is Reason.PAST_DEADLINE
    assert told.night.game_id == club.games[0]


def test_only_the_readers_own_clubs_games_can_be_chosen(
    client: TestClient, club: Club, sqlite_engine: Engine
) -> None:
    other = Club(client, sqlite_engine)
    client.post(f"/games/{other.games[0]}/cancel", json={"refunded": True})

    with Session(sqlite_engine) as db:
        listed = games_to_choose_from(db, other.people["王小明"]["id"])

    assert [night.game_id for night in listed] == other.games[1:]


def test_a_button_carries_the_whole_plan_within_lines_limit() -> None:
    expires = datetime(2031, 8, 14, 12, 0, tzinfo=UTC)
    people = tuple(range(1_000_000, 1_000_010))
    everything = Plan(Action.CANCEL_SIGNUP, 1_000_000, people, 1_000_000)
    buttons = [
        Button(Step.CONFIRM, everything, "0" * 16, expires),
        Button(Step.CONFIRM, Plan(Action.LEAVE, 7), "0" * 16, expires),
        Button(Step.CHOOSE_ANOTHER, Plan(Action.LEAVE, 7)),
        Button(Step.SHOW, Plan(Action.ROSTER, 7)),
    ]

    assert all(len(button.packed()) <= 300 for button in buttons)
    assert [Button.unpacked(button.packed()) for button in buttons] == buttons


@pytest.mark.parametrize(
    "data",
    [
        "",
        "cancel",
        "k=see&a=leave",
        "k=see&a=games&g=1",
        "k=do&a=roster&g=1&d=0&t=0",
        "k=do&a=leave&g=1",
        "k=do&a=leave&g=1&d=0",
        "a=leave&g=1&d=0&t=0",
    ],
)
def test_a_button_nobody_made_is_not_read(data: str) -> None:
    with pytest.raises((ValueError, KeyError)):
        Button.unpacked(data)

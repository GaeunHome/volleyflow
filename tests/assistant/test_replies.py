"""Tests for the assistant's cards, filled in through the API the app uses."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import HTTPException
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
from tests.api.test_error_catalogue import _refusals, _render
from tests.assistant.reading import actions, beyond_lines_limits, facts, words
from volleyflow.api.invites import invite_token
from volleyflow.api.routes._people import _today_in_taiwan
from volleyflow.api.schemas import CLUB_NAME_MAX
from volleyflow.assistant import replies, views
from volleyflow.assistant.proposals import (
    CHANGES,
    Button,
    Money,
    Move,
    Outcome,
    Plan,
    Reason,
    RefusedError,
    Step,
)
from volleyflow.assistant.replies import reason_for
from volleyflow.assistant.requests import (
    COMMANDS,
    Action,
    Asked,
    Listed,
    Which,
    read_request,
)
from volleyflow.assistant.views import Night, Roster
from volleyflow.db.models import PlayerRow
from volleyflow.notify import reminders
from volleyflow.notify.line_client import Card

TODAY = date(2031, 8, 14)
NIGHT = Night(7, 1, "週二排球", date(2031, 8, 19), "8/19（二）20:00")
ANOTHER = Button(Step.CHOOSE_ANOTHER, Plan(Action.LEAVE, 7))
CONFIRM = Button(
    Step.CONFIRM, Plan(Action.LEAVE, 7), "0" * 16, datetime(2031, 8, 14, tzinfo=UTC)
)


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


def _games_card(db: Session, player_id: int) -> Card:
    clubs = views.my_clubs(db, player_id)
    return replies.games_card(
        [(club, views.my_games(db, player_id, club)) for club in clubs], TODAY
    )


def _balance_card(db: Session, player_id: int) -> Card:
    return replies.balance_card(views.my_balances(db, player_id))


# --- Looking things up --------------------------------------------------


def test_a_member_is_told_where_they_stand_in_each_coming_game(
    client: TestClient, db_session: Session
) -> None:
    club = create_club(client, "週二排球")
    member = _member(client, club, "小明")
    season = start_season(
        client,
        club_id=club["id"],
        member_names=["小明"],
        game_dates=["2031-08-19", "2031-08-26", "2031-09-09"],
        game_start_time="20:00",
        game_end_time="22:00",
    )
    _, away, off = (game["id"] for game in season["games"])
    client.patch(f"/games/{away}", json={"start_time": "19:30", "end_time": "21:30"})
    client.post("/absences", json={"player_name": "小明", "game_id": away})
    assert client.post(f"/games/{off}/cancel", json={"refunded": True}).is_success

    card = _games_card(db_session, member["id"])

    assert words(card) == [
        "週二排球",
        "您的場次",
        *("8/19", "週二", "下週二", "20:00", "預計出席", "›"),
        *("8/26", "週二", "下下週二", "19:30", "已請假", "›"),
        *("9/9", "週二", "4 週後", "20:00", "本場取消"),
    ]
    assert actions(card)["查看全部場次"]["uri"] == "https://liff.line.me/app"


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

    card = _games_card(db_session, guest["id"])

    shown = [word for word in words(card) if word.endswith("報名") or "候補" in word]
    assert shown == ["已報名", "候補第 2", "未報名"]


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

    [club_card] = [views.my_clubs(db_session, member["id"])[0]]
    card = replies.games_card(
        [(club_card, views.my_games(db_session, member["id"], club_card))], today
    )

    assert [word for word in words(card) if "/" in word] == [
        f"{day.month}/{day.day}" for day in dates[1:5]
    ]


def test_a_club_with_nothing_coming_up_says_so(
    client: TestClient, db_session: Session
) -> None:
    member = _member(client, create_club(client), "小明")

    assert "目前無未來場次。" in words(_games_card(db_session, member["id"]))


def test_the_balance_is_the_figure_the_app_shows(
    client: TestClient, db_session: Session
) -> None:
    club = create_club(client, "週二排球")
    member = _member(client, club, "小明")
    season = start_season(
        client,
        club_id=club["id"],
        total_venue_cost="36000",
        capacity=18,
        member_names=["小明"],
    )
    payments = f"/clubs/{club['id']}/players/{member['id']}/payments"

    told = []
    for paid in (None, "2000", "57"):
        if paid is not None:
            client.post(payments, json={"amount": paid, "season_id": season["id"]})
        card = _balance_card(db_session, member["id"])
        in_the_app = _balance_in_the_app(client, member, club["id"])
        told.append((*words(card)[2:], in_the_app))

    assert told == [
        ("週二排球", "應繳", "$2,000", "-2000"),
        ("週二排球", "已結清", "$0", "0"),
        ("週二排球", "餘額", "$57", "57"),
    ]
    ledger = f"https://liff.line.me/ledger?club={club['id']}"
    assert actions(card)["查看明細"]["uri"] == ledger


def test_clubs_are_shown_apart_and_a_pending_one_is_not(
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

    money = _balance_card(db_session, member["id"])
    games = _games_card(db_session, member["id"])

    assert words(money) == [
        "您參加的 2 個球隊",
        "您的帳務",
        "第一隊",
        "應繳",
        "$2,000",
        "第二隊",
        "已結清",
        "$0",
    ]
    # The button opens the one there is something to pay in.
    ledger = f"https://liff.line.me/ledger?club={first['id']}"
    assert actions(money)["查看明細"]["uri"] == ledger
    assert games.contents["type"] == "carousel"
    assert [words(Card("", club))[0] for club in games.contents["contents"]] == [
        "第一隊",
        "第二隊",
    ]


@pytest.fixture
def played(client: TestClient) -> dict[str, Any]:
    """小明 is away with 阿強 in their place, and 後到 waits."""
    club = create_club(client, "週二排球")
    season = start_season(
        client,
        club_id=club["id"],
        member_names=["小明", "小華", "小美"],
        game_dates=["2031-08-19"],
        game_start_time="20:00",
        capacity=4,
        minimum_roster=1,
    )
    club["game"] = season["games"][0]["id"]
    client.post(
        "/absences",
        json={
            "player_name": "小明",
            "game_id": club["game"],
            "substitute": {"player_name": "阿強"},
        },
    )
    for name in ("訪客甲", "後到"):
        client.post("/drop-ins", json={"player_name": name, "game_id": club["game"]})
    return club


def test_a_roster_names_who_plays_who_is_away_and_who_waits(
    client: TestClient, db_session: Session, played: dict[str, Any]
) -> None:
    member = _member(client, played, "看名單的人")
    for player in db_session.query(PlayerRow):
        genders = {"小明": "male", "小華": "male", "小美": "female"}
        player.gender = genders.get(player.name)
    db_session.commit()

    card = replies.roster_card(
        views.roster(
            db_session, db_session.get_one(PlayerRow, member["id"]), played["game"]
        ),
        TODAY,
    )

    assert words(card) == [
        "週二排球・下週二",
        "8/19（二）20:00",
        "4 / 4 人",
        "已額滿",
        "男 1",
        "小華",
        "女 1",
        "小美",
        "未填性別 2",
        "阿強",
        "訪客甲",
        "請假 1",
        "小明（代打 阿強）",
        "候補 1",
        "1. 後到",
    ]


def test_a_roster_with_room_says_how_much_and_leaves_out_empty_lists() -> None:
    roster = Roster(
        NIGHT,
        capacity=6,
        men=("小明", "小華", "小強", "阿凱"),
        women=(),
        unsaid=(),
        away=(),
        queued=(),
        reader=1,
        standing=views.Standing.CALLED_OFF,
    )

    card = replies.roster_card(roster, TODAY)

    assert words(card)[2:] == [
        "4 / 6 人",
        "尚有 2 位",
        "男 4",
        "小明",
        "小華",
        "小強",
        "阿凱",
    ]
    assert actions(card) == {}


def test_a_roster_is_refused_to_anybody_outside_the_club(
    client: TestClient, db_session: Session, played: dict[str, Any]
) -> None:
    outsider = _member(client, create_club(client, "別的球隊"), "外人")

    with pytest.raises(HTTPException, match="not a member of this club"):
        views.roster(
            db_session, db_session.get_one(PlayerRow, outsider["id"]), played["game"]
        )


def test_every_game_listed_leads_to_its_roster_except_one_called_off(
    client: TestClient, db_session: Session
) -> None:
    club = create_club(client)
    member = _member(client, club, "小明")
    season = start_season(
        client,
        club_id=club["id"],
        member_names=["小明"],
        game_dates=["2031-08-19", "2031-08-26"],
    )
    first, off = (game["id"] for game in season["games"])
    client.post(f"/games/{off}/cancel", json={"refunded": True})

    [bubble] = [_games_card(db_session, member["id"]).contents]

    [_, lines] = bubble["body"]["contents"]
    pressed = [line.get("action", {}).get("data") for line in lines["contents"]]
    assert pressed == [Button(Step.SHOW, Plan(Action.ROSTER, first)).packed(), None]


# --- Changes ------------------------------------------------------------


def test_a_card_states_the_outcome_and_a_finished_change_repeats_it() -> None:
    outcome = Outcome(
        Action.SIGN_UP,
        NIGHT,
        ((Move.PLAYS, "小明"), (Move.PLAYS, "小華"), (Move.QUEUES, "小美")),
        ((Money.FEE_EACH, "225"), (Money.FEE_ONCE_PLAYING, "225")),
    )
    same = {
        "報名": "小明、小華",
        "候補": "小美",
        "費用": "每位 $225",
        "候補費用": "遞補上場才收 $225",
    }

    asked = replies.confirm_card(outcome, CONFIRM, TODAY, ANOTHER)
    done = replies.done_card(outcome, TODAY)

    assert words(asked)[:4] == ["週二排球", "確認報名", "8/19（二）20:00", "下週二"]
    assert words(done)[:4] == ["週二排球", "已完成報名", "8/19（二）20:00", "下週二"]
    assert facts(asked) == facts(done) == same
    assert {label: action.get("data") for label, action in actions(asked).items()} == {
        "確認報名": CONFIRM.packed(),
        "其他場次": ANOTHER.packed(),
        "取消": replies.CANCEL_DATA,
    }
    assert list(actions(done)) == ["查看名單"]


def test_signing_up_for_a_full_game_is_called_joining_the_queue() -> None:
    outcome = Outcome(Action.SIGN_UP, NIGHT, ((Move.QUEUES, "小美"),))

    asked = replies.confirm_card(outcome, CONFIRM, TODAY)
    done = replies.done_card(outcome, TODAY)

    assert words(asked)[1] == "確認加入候補"
    assert list(actions(asked)) == ["確認加入候補", "取消"]
    assert words(done)[1] == "已加入候補"


def test_a_card_shown_again_says_the_roster_has_changed() -> None:
    outcome = Outcome(Action.LEAVE, NIGHT, ((Move.AWAY, "小明"),))

    again = replies.confirm_card(outcome, CONFIRM, TODAY, changed_since=True)

    assert words(again)[2] == "名單已有異動，請重新確認。"


def test_a_change_for_somebody_else_says_whose_it_is() -> None:
    outcome = Outcome(
        Action.LEAVE,
        NIGHT,
        ((Move.AWAY, "小華"),),
        ((Money.REFUND_IF_COVERED, ""),),
        whose="小華",
    )

    confirm = replies.confirm_card(outcome, CONFIRM, TODAY)
    done = replies.done_card(outcome, TODAY)

    assert words(confirm)[1] == "確認為小華請假"
    assert "確認為小華請假" in actions(confirm)
    assert words(done)[1] == "已為小華請假"


# --- Who has not paid ---------------------------------------------------


@pytest.fixture
def owing(client: TestClient) -> dict[str, Any]:
    """Two fixed members, one of whom has paid; and three drop-ins: one who
    has not paid for a night played, one who has, and one whose night is
    still to come.
    """
    today = _today_in_taiwan()
    played, coming = (today - timedelta(days=7), today + timedelta(days=7))
    club = create_club(client, "週二排球")
    fixed = [_member(client, club, name) for name in ("小明", "小華")]
    season = start_season(
        client,
        club_id=club["id"],
        member_names=["小明", "小華"],
        game_dates=[played.isoformat(), coming.isoformat()],
        game_start_time="20:00",
        total_venue_cost="4000",
        capacity=10,
        minimum_roster=1,
    )
    guests = {}
    for name, game in (("沒付", 0), ("付了", 0), ("下週", 1)):
        response = client.post(
            "/drop-ins",
            json={"player_name": name, "game_id": season["games"][game]["id"]},
        )
        assert response.is_success, response.text
        guests[name] = response.json()["player_id"]
    for player, amount, night in (
        (fixed[1]["id"], "400", None),
        (guests["付了"], "200", season["games"][0]["id"]),
    ):
        response = client.post(
            f"/clubs/{club['id']}/players/{player}/payments",
            json={"amount": amount, "season_id": season["id"], "game_id": night},
        )
        assert response.is_success, response.text
    return {**club, "season": season["id"], "fixed": fixed}


def _organizer(client: TestClient, db: Session) -> PlayerRow:
    token = client.headers["Authorization"].removeprefix("Bearer ")
    return db.query(PlayerRow).filter_by(line_user_id=token).one()


def test_an_organizer_is_told_who_still_owes_and_for_what(
    client: TestClient, db_session: Session, owing: dict[str, Any]
) -> None:
    me = _organizer(client, db_session)

    [club] = views.clubs_i_run(db_session, me)
    found = views.unpaid(db_session, me, club)

    # A night still to come is paid for on the night.
    assert [(debt.name, debt.amount) for debt in found.fees] == [("小明", 400)]
    assert [(debt.name, debt.amount) for debt in found.nights] == [("沒付", 200)]
    assert words(replies.unpaid_card([found]))[:7] == [
        "週二排球",
        "未繳名單",
        "2 人",
        "$600",
        "季費 1",
        "小明",
        "$400",
    ]


def test_the_figures_are_the_ones_the_app_shows(
    client: TestClient, db_session: Session, owing: dict[str, Any]
) -> None:
    me = _organizer(client, db_session)

    found = views.unpaid(db_session, me, views.clubs_i_run(db_session, me)[0])

    shown = {
        balance["player_id"]: -Decimal(balance["through_season"])
        for balance in client.get(
            f"/clubs/{owing['id']}/balances", params={"season_id": owing["season"]}
        ).json()
    }
    unpaid, paid = (member["id"] for member in owing["fixed"])
    assert shown[unpaid] == found.fees[0].amount
    assert shown[paid] == 0


def test_a_club_that_has_been_paid_in_full_says_so() -> None:
    card = replies.unpaid_card([views.Unpaid(views.MyClub(1, "週二排球"), (), ())])

    assert words(card) == ["週二排球", "未繳名單", "全部已收"]


def test_who_owes_is_refused_to_anybody_but_the_organizer(
    db_session: Session, owing: dict[str, Any]
) -> None:
    member = db_session.get_one(PlayerRow, owing["fixed"][1]["id"])
    club = views.my_clubs(db_session, member.id)[0]

    with pytest.raises(HTTPException) as refused:
        views.unpaid(db_session, member, club)

    assert refused.value.status_code == 403
    assert views.clubs_i_run(db_session, member) == []
    assert views.people_i_run(db_session, member) == []


def test_an_organizer_can_act_for_everybody_in_the_club_fixed_members_first(
    client: TestClient, db_session: Session, owing: dict[str, Any]
) -> None:
    me = _organizer(client, db_session)

    names = views.people_i_run(db_session, me)

    assert names[:2] == ["小明", "小華"]
    assert set(names[2:]) == {"沒付", "付了", "下週"}


# --- Asking, and saying no ----------------------------------------------


def test_a_choice_names_the_club_and_how_soon_each_game_is() -> None:
    other = Night(8, 2, "砂潮球隊", date(2031, 8, 27), "8/27（三）19:00")
    plans = [Plan(Action.LEAVE, 7), Plan(Action.LEAVE, 8)]

    card = replies.choices_card(
        Which.SEVERAL, list(zip(plans, [NIGHT, other], strict=True)), TODAY
    )

    assert words(card) == [
        "您參加的 2 個球隊",
        "請假：選擇場次",
        "一次辦理一場，請逐場選擇。",
        "8/19（二）20:00",
        "週二排球・下週二",
        "›",
        "8/27（三）19:00",
        "砂潮球隊・下下週三",
        "›",
    ]
    one_club = replies.choices_card(Which.UNSAID, [(plans[0], NIGHT)], TODAY)
    assert words(one_club)[2:] == ["8/19（二）20:00", "下週二", "›"]
    # A choice brings up that game's card, and confirms nothing by itself.
    assert [Button.unpacked(a["data"]) for a in actions(card).values()] == [
        Button(Step.SHOW, plan) for plan in plans
    ]


def test_a_choice_between_two_kinds_of_change_says_which_each_is() -> None:
    other = Night(8, 2, "砂潮球隊", date(2031, 8, 27), "8/27（三）19:00")
    plans = [Plan(Action.LEAVE, 7), Plan(Action.CANCEL_SIGNUP, 8)]

    card = replies.choices_card(
        Which.UNSAID, list(zip(plans, [NIGHT, other], strict=True)), TODAY
    )

    assert words(card)[1] == "選擇場次"
    assert "週二排球・下週二・請假" in words(card)
    assert "砂潮球隊・下下週三・取消報名" in words(card)


@pytest.mark.parametrize(
    ("day", "said"),
    [(date(2031, 8, 19), "下週二"), (date(2031, 9, 9), "9/9 ")],
    ids=["a day with a name", "a day too far off to have one"],
)
def test_the_menu_says_only_what_needs_no_model_to_be_understood(
    day: date, said: str
) -> None:
    menu = replies.menu_card(day, TODAY)
    games = [Listed(day, "20:00", "週二排球")]

    pressed = [action["text"] for action in actions(menu).values()]
    examples = [line.strip("「」") for line in words(menu) if line.startswith("「")]

    assert pressed
    assert set(pressed) <= set(COMMANDS)
    assert {line: read_request(line, TODAY, games) for line in examples} == {
        f"{said}請假": Asked(Action.LEAVE, game=1),
        f"{said}幫小美報名": Asked(
            Action.SIGN_UP, game=1, myself=False, people=("小美",)
        ),
        f"{said}請假，小明代打": Asked(Action.SUBSTITUTE, game=1, substitute="小明"),
        f"{said}有誰會來": Asked(Action.ROSTER, game=1),
    }


def test_an_organizer_is_shown_what_only_they_can_ask() -> None:
    menu = replies.menu_card(NIGHT.day, TODAY, somebody="小華")
    games = [Listed(NIGHT.day, NIGHT.when, NIGHT.club)]

    assert "「小華下週二請假」" in words(menu)
    assert list(actions(menu))[-1] == "未繳名單"
    assert read_request("小華下週二請假", TODAY, games, ["小華"]) == Asked(
        Action.LEAVE, game=1, myself=False, people=("小華",)
    )
    assert "未繳名單" not in actions(replies.menu_card(NIGHT.day, TODAY))


def test_a_refusal_about_somebody_else_does_not_speak_of_the_reader() -> None:
    for refused in (
        RefusedError(Reason.NOT_FIXED),
        RefusedError(Reason.NO_LEAVE_AHEAD),
        RefusedError(Reason.NO_LEAVE),
        "This player already has an absence recorded for this game",
        "Player is not a fixed member of this season",
    ):
        assert "小華" in replies.reason_for(refused, "小華")
        assert "您" not in replies.reason_for(refused, "小華")
        assert "您" in replies.reason_for(refused)


def test_a_refusal_names_the_game_and_what_else_can_be_done() -> None:
    already = replies.refusal_card(
        "張三 already has an absence recorded for this game",
        Action.LEAVE,
        TODAY,
        NIGHT,
        ANOTHER,
    )
    nowhere = replies.refusal_card(RefusedError(Reason.NO_GAMES), Action.LEAVE, TODAY)

    assert words(already) == [
        "週二排球",
        "無法請假",
        "8/19（二）20:00",
        "下週二",
        "您本場已經請假。",
    ]
    assert list(actions(already)) == ["其他場次", "查看名單"]
    assert words(nowhere)[1:] == ["無法請假", "目前無未來場次。"]
    assert list(actions(nowhere)) == ["開啟 VolleyFlow"]


def test_naming_nobody_is_a_question_not_a_failure() -> None:
    card = replies.refusal_card(
        RefusedError(Reason.SUBSTITUTE_UNNAMED), Action.SUBSTITUTE, TODAY
    )

    assert words(card)[1] == "指定代打"


def test_every_refusal_a_change_can_meet_is_worded_in_chinese() -> None:
    # The refusals of the routes the assistant calls and of the rules under
    # them, read from the source so that a new one cannot be missed.
    reachable = {
        template
        for filename, detail in _refusals()
        if filename in {"attendance.py", "_attendance.py"}
        for template in (_render(detail) or "").split("\n")
    }
    unworded = {
        template
        for template in reachable
        if reason_for(template.replace("{}", "18")) == reason_for("something new")
    }

    # Asked for by id, which only the assistant itself supplies, or raised
    # by promoting from the queue, which it cannot do.
    assert unworded == {
        "No {} with id {}",
        "No waitlist entry with id {}",
        "No drop-in with id {}",
        "No drop-in with id {} in this game",
        "{} is no longer in this club",
    }
    for reason in Reason:
        assert reason_for(RefusedError(reason, "小明")) != reason_for("something new")


def test_no_card_is_beyond_what_line_accepts() -> None:
    longest = Night(10**9, 10**9, "隊" * CLUB_NAME_MAX, TODAY, "12/30（二）20:00")
    name = "名" * 20
    everybody = tuple((move, name) for move in Move for _ in range(10))
    fees = tuple((money, "1000") for money in Money)
    everyone = tuple(range(10**9, 10**9 + 10))
    plan = Plan(Action.CANCEL_SIGNUP, 10**9, everyone, 10**9)
    confirm = Button(Step.CONFIRM, plan, "0" * 16, datetime(2031, 8, 14, tzinfo=UTC))
    another = Button(Step.CHOOSE_ANOTHER, plan)
    roster = Roster(
        longest,
        capacity=30,
        men=(name,) * 15,
        women=(name,) * 10,
        unsaid=(name,) * 5,
        away=((name, name),) * 30,
        queued=(name,) * 30,
        reader=10**9,
        standing=views.Standing.QUEUED,
    )
    club = views.MyClub(1, longest.club)
    waiting = views.MyGame(longest, views.Standing.QUEUED, 9)
    games = [waiting] * views._GAMES_SHOWN
    debts = (views.Debt(name, Decimal(99999), f"{name}、{name}等"),) * 30
    owed = views.Unpaid(club, debts, debts)
    cards = [
        replies.menu_card(date(2031, 12, 30), TODAY),
        replies.no_club_card(),
        replies.roster_card(roster, TODAY, another),
        replies.games_card([(club, games)] * 30, TODAY),
        replies.balance_card([(club, Decimal(-99999))] * 30),
        replies.unpaid_card([owed]),
        replies.unpaid_card([owed] * 2),
        replies.unpaid_card([owed] * 30),
        replies.menu_card(date(2031, 12, 30), TODAY, somebody=name),
        replies.choices_card(Which.SEVERAL, [(plan, longest)] * 5, TODAY),
        *(
            replies.refusal_card(
                RefusedError(reason, name), Action.SUBSTITUTE, TODAY, longest, another
            )
            for reason in Reason
        ),
    ]
    for action in CHANGES:
        outcome = Outcome(action, longest, everybody, fees, whose=name)
        cards.append(
            replies.confirm_card(outcome, confirm, TODAY, another, changed_since=True)
        )
        cards.append(replies.done_card(outcome, TODAY))

    assert [wrong for card in cards for wrong in beyond_lines_limits(card)] == []

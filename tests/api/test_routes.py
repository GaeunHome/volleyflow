"""Tests for the API routes."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, text
from sqlalchemy.orm import Session

from tests.api.factories import auth_headers, create_club, identify, join_club
from tests.api.factories import start_season as _start_season
from volleyflow.api.invites import invite_token
from volleyflow.api.main import app
from volleyflow.api.routes import reports
from volleyflow.api.routes._people import _today_in_taiwan
from volleyflow.db.models import AbsenceRow, DropInRow, PlayerRow


def test_list_seasons_summarizes_each_season(client: TestClient) -> None:
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice"]
    )

    response = client.get(f"/clubs/{season['club_id']}/seasons")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["first_game_date"] == "2026-08-18"
    assert body[0]["last_game_date"] == "2026-08-25"
    assert body[0]["total_games"] == 2
    assert body[0]["member_count"] == 1
    assert body[0]["settled"] is False


def test_list_seasons_reflects_settled_status(client: TestClient) -> None:
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice"]
    )
    client.post(f"/seasons/{season['id']}/settle")

    body = client.get(f"/clubs/{season['club_id']}/seasons").json()

    assert body[0]["settled"] is True


def test_list_seasons_is_empty_with_no_seasons(client: TestClient) -> None:
    club = create_club(client)

    response = client.get(f"/clubs/{club['id']}/seasons")

    assert response.json() == []


def test_list_seasons_only_shows_this_clubs_seasons(client: TestClient) -> None:
    club_a_season = _start_season(client, member_names=["Alice"])
    club_b = create_club(client)
    _start_season(client, member_names=["Alice"], club_id=club_b["id"])

    # create_club above re-pointed the client at club B's organizer, who
    # can't read club A any more — ask as club A's own organizer.
    body = client.get(
        f"/clubs/{club_a_season['club_id']}/seasons",
        headers=auth_headers(club_a_season["organizer_token"]),
    ).json()

    assert [s["id"] for s in body] == [club_a_season["id"]]


def _club_with_seasons(client: TestClient, count: int) -> int:
    """A club with `count` seasons, each with its own games and members."""
    club = create_club(client)
    for n in range(count):
        _start_season(
            client,
            club_id=club["id"],
            game_dates=[f"{2031 + n}-08-{day:02d}" for day in range(5, 6 + n)],
            member_names=[f"Member{m}" for m in range(n + 1)],
        )
    return int(club["id"])


def test_list_seasons_summarizes_every_season_on_its_own(client: TestClient) -> None:
    club_id = _club_with_seasons(client, 3)

    body = client.get(f"/clubs/{club_id}/seasons").json()

    assert [
        (s["first_game_date"], s["last_game_date"], s["total_games"], s["member_count"])
        for s in body
    ] == [
        ("2033-08-05", "2033-08-07", 3, 3),
        ("2032-08-05", "2032-08-06", 2, 2),
        ("2031-08-05", "2031-08-05", 1, 1),
    ]


def test_list_seasons_costs_the_same_however_many_seasons_a_club_has(
    client: TestClient, sqlite_engine: Engine
) -> None:
    # Every page asks for the season picker as it opens, and a club adds a
    # season every few months: a query per season would make the oldest
    # clubs the slowest to open.
    def statements_to_list(club_id: int) -> int:
        statements: list[str] = []

        def count(*_args: Any) -> None:
            statements.append("")

        event.listen(sqlite_engine, "before_cursor_execute", count)
        try:
            assert client.get(f"/clubs/{club_id}/seasons").status_code == 200
        finally:
            event.remove(sqlite_engine, "before_cursor_execute", count)
        return len(statements)

    one = statements_to_list(_club_with_seasons(client, 1))
    four = statements_to_list(_club_with_seasons(client, 4))

    assert four == one


def test_start_season_creates_games_and_members(client: TestClient) -> None:
    body = _start_season(client)

    assert body["total_venue_cost"] == "10000"
    assert len(body["games"]) == 2
    assert len(body["member_ids"]) == 2


def test_start_season_reuses_an_existing_player_by_name(client: TestClient) -> None:
    club = create_club(client)
    first = _start_season(client, member_names=["Alice"], club_id=club["id"])
    second = _start_season(client, member_names=["Alice"], club_id=club["id"])

    assert first["member_ids"] == second["member_ids"]


def test_start_season_treats_the_same_name_in_different_clubs_as_different_people(
    client: TestClient,
) -> None:
    first = _start_season(client, member_names=["Alice"])
    second = _start_season(client, member_names=["Alice"])

    assert first["member_ids"] != second["member_ids"]


def test_start_season_rejects_an_empty_game_list(client: TestClient) -> None:
    club = create_club(client)

    response = client.post(
        f"/clubs/{club['id']}/seasons",
        json={
            "total_venue_cost": "10000",
            "game_dates": [],
            "member_names": ["Alice"],
        },
    )

    assert response.status_code == 422


def test_record_absence_for_a_member_succeeds(client: TestClient) -> None:
    season = _start_season(client)
    game_id = season["games"][0]["id"]

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["player_id"] == season["member_ids"][0]
    assert body["game_id"] == game_id


def test_record_absence_for_an_unknown_game_returns_404(client: TestClient) -> None:
    _start_season(client)

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": 999_999}
    )

    assert response.status_code == 404


def test_record_absence_for_an_unknown_player_returns_404(client: TestClient) -> None:
    season = _start_season(client)
    game_id = season["games"][0]["id"]

    response = client.post(
        "/absences", json={"player_name": "Nobody", "game_id": game_id}
    )

    assert response.status_code == 404


def test_record_absence_for_a_non_member_returns_400(client: TestClient) -> None:
    club = create_club(client)
    season = _start_season(client, member_names=["Alice"], club_id=club["id"])
    game_id = season["games"][0]["id"]
    # Carol is in the same club (via a different season), but not this one.
    _start_season(client, member_names=["Carol"], club_id=club["id"])

    response = client.post(
        "/absences", json={"player_name": "Carol", "game_id": game_id}
    )

    assert response.status_code == 400


def test_record_absence_for_a_player_in_a_different_club_returns_404(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    _start_season(client, member_names=["Carol"])  # a different club entirely

    response = client.post(
        "/absences", json={"player_name": "Carol", "game_id": game_id}
    )

    assert response.status_code == 404


def test_sign_up_confirms_when_there_is_room(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]

    response = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game_id}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "confirmed"


def test_sign_up_waitlists_once_the_game_is_full(client: TestClient) -> None:
    # capacity=1 and one member fills it before anyone else can join
    season = _start_season(client, member_names=["Alice"], capacity=1)
    game_id = season["games"][0]["id"]

    response = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game_id}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "waitlisted"


def test_absence_promotes_the_earliest_waitlisted_player(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=1)
    game_id = season["games"][0]["id"]
    waitlisted = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game_id}
    )
    assert waitlisted.json()["status"] == "waitlisted"

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )

    assert response.json()["promoted_from_waitlist"] == waitlisted.json()["player_id"]


def test_absence_with_nobody_waiting_promotes_nobody(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )

    assert response.json()["promoted_from_waitlist"] is None


def test_cancel_marks_the_drop_in_cancelled(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    signup = client.post("/drop-ins", json={"player_name": "Carol", "game_id": game_id})
    drop_in_id = signup.json()["id"]

    response = client.post(f"/drop-ins/{drop_in_id}/cancel")

    assert response.status_code == 200
    assert response.json()["cancelled_at"] is not None


def test_cancel_promotes_the_earliest_waitlisted_player(client: TestClient) -> None:
    # 1 member + capacity 2 leaves exactly one open drop-in slot.
    season = _start_season(client, member_names=["Alice"], capacity=2)
    game_id = season["games"][0]["id"]
    confirmed = client.post(
        "/drop-ins", json={"player_name": "Bob", "game_id": game_id}
    )
    waitlisted = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game_id}
    )
    assert confirmed.json()["status"] == "confirmed"
    assert waitlisted.json()["status"] == "waitlisted"

    response = client.post(f"/drop-ins/{confirmed.json()['id']}/cancel")

    assert response.json()["promoted_from_waitlist"] == waitlisted.json()["player_id"]


def test_cancel_rejects_an_already_cancelled_drop_in(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    signup = client.post("/drop-ins", json={"player_name": "Carol", "game_id": game_id})
    drop_in_id = signup.json()["id"]
    client.post(f"/drop-ins/{drop_in_id}/cancel")

    response = client.post(f"/drop-ins/{drop_in_id}/cancel")

    assert response.status_code == 400


def test_cancel_an_unknown_drop_in_returns_404(client: TestClient) -> None:
    create_club(client)

    response = client.post("/drop-ins/999999/cancel")

    assert response.status_code == 404


def _clean_season(client: TestClient) -> dict[str, Any]:
    """total_venue_cost=10000, 8 games, capacity 5 -> share_per_game = 250.

    Capacity matches the roster here — a full season, which is the case
    the arithmetic in these tests is written for. The price is divided
    by capacity, not by how many are on the roster today; see
    pricing.share_per_game.
    """
    return _start_season(
        client,
        total_venue_cost="10000",
        game_dates=[f"2026-08-{18 + i:02d}" for i in range(8)],
        member_names=["Alice", "Bob", "Carol", "Dave", "Eve"],
        capacity=5,
    )


def test_settlement_baseline_charges_full_season_fee(client: TestClient) -> None:
    season = _clean_season(client)

    response = client.get(f"/seasons/{season['id']}/settlement")

    assert response.status_code == 200
    body = response.json()
    assert len(body["members"]) == 5
    for member in body["members"]:
        assert member["season_fee"] == "2000"
        assert member["refund"] == "0"
        assert member["net"] == "-2000"


def test_settlement_refunds_a_covered_absence(client: TestClient) -> None:
    season = _clean_season(client)
    game_id = season["games"][0]["id"]
    client.post("/absences", json={"player_name": "Alice", "game_id": game_id})
    client.post("/drop-ins", json={"player_name": "Frank", "game_id": game_id})

    response = client.get(f"/seasons/{season['id']}/settlement")

    body = response.json()
    alice = next(m for m in body["members"] if m["player_name"] == "Alice")
    assert alice["refund"] == "250"
    assert alice["net"] == "-1750"


def test_settlement_for_an_unknown_season_returns_404(client: TestClient) -> None:
    create_club(client)

    response = client.get("/seasons/999999/settlement")

    assert response.status_code == 404


def test_get_season_lists_games_and_members(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice", "Bob"])

    response = client.get(f"/seasons/{season['id']}")

    assert response.status_code == 200
    body = response.json()
    assert {m["name"] for m in body["members"]} == {"Alice", "Bob"}
    assert len(body["games"]) == 2
    assert body["games"][0]["absences"] == []
    assert body["games"][0]["confirmed_drop_ins"] == []
    assert body["games"][0]["waitlist_entries"] == []


def test_get_season_reflects_absences_signups_and_waitlist(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=1)
    game_id = season["games"][0]["id"]
    alice_absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    bob_signup = client.post(
        "/drop-ins", json={"player_name": "Bob", "game_id": game_id}
    )
    carol_signup = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game_id}
    )

    response = client.get(f"/seasons/{season['id']}")

    game = next(g for g in response.json()["games"] if g["id"] == game_id)
    # Bob signed himself up; he is not Alice's 代打 and never agreed to
    # be. Her absence is refunded all the same, because somebody is in
    # the slot — that is the money rule, reported separately.
    assert game["absences"] == [
        {
            "id": alice_absence["id"],
            "player_name": "Alice",
            "covered_by": None,
            "avatar_url": None,
            "filled_by": "Bob",
        }
    ]
    assert game["confirmed_drop_ins"] == [
        {
            "id": bob_signup.json()["id"],
            "player_id": bob_signup.json()["player_id"],
            "player_name": "Bob",
            "gender": None,
            # The roster names whoever signed a guest up. Null when they
            # signed themselves up, which is most rows; here the
            # organizer did it, so it is their name.
            "avatar_url": None,
            "brought_by_name": "Test Organizer",
            # He is a 臨打, not anybody's 代打 — see the absence above.
            "covering": None,
            # The organizer signed him up in this test.
            "signed_up_by_me": True,
        }
    ]
    assert game["waitlist_entries"] == [
        {
            "id": carol_signup.json()["id"],
            "player_name": "Carol",
            "gender": None,
            # Queued by the organizer, who may take her back out.
            "signed_up_by_me": True,
            "avatar_url": None,
            "brought_by_name": "Test Organizer",
        }
    ]


def test_get_season_for_an_unknown_season_returns_404(client: TestClient) -> None:
    create_club(client)  # an identified caller, so this isn't a 401

    response = client.get("/seasons/999999")

    assert response.status_code == 404


def test_health_check_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# --- cancelling an absence -------------------------------------------------


def test_cancel_absence_succeeds_when_uncovered(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()

    response = client.post(f"/absences/{absence['id']}/cancel")

    assert response.status_code == 200
    assert response.json()["id"] == absence["id"]
    body = client.get(f"/seasons/{season['id']}").json()
    game = next(g for g in body["games"] if g["id"] == game_id)
    assert game["absences"] == []


def test_cancel_absence_rejects_already_cancelled(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    client.post(f"/absences/{absence['id']}/cancel")

    response = client.post(f"/absences/{absence['id']}/cancel")

    assert response.status_code == 400


def test_cancelling_an_absence_puts_the_stand_in_back_in_the_queue(
    client: TestClient,
) -> None:
    """The member is playing after all, so the slot they released closes
    again and Bob returns to where he was waiting.

    Refusing it outright would be a dead end: the app offers no way to
    ask the organizer, so a member who could play after all would be
    stuck. The change deadline is what limits the churn.
    """
    season = _start_season(client, member_names=["Alice"], capacity=1)
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    bob = client.post(
        "/drop-ins", json={"player_name": "Bob", "game_id": game_id}
    ).json()

    response = client.post(f"/absences/{absence['id']}/cancel")

    assert response.status_code == 200
    assert response.json()["released_player_id"] == bob["player_id"]
    game = next(
        g
        for g in client.get(f"/seasons/{season['id']}").json()["games"]
        if g["id"] == game_id
    )
    assert game["confirmed_drop_ins"] == []
    assert [w["player_name"] for w in game["waitlist_entries"]] == ["Bob"]
    ledger = client.get(
        f"/clubs/{season['club_id']}/players/{bob['player_id']}/ledger"
    ).json()
    assert ledger["balance"] == "0", "charged when promoted, refunded when released"


def test_cancelling_an_absence_keeps_the_stand_in_when_another_slot_is_open(
    client: TestClient,
) -> None:
    """Regression: Bob was sent to the queue although Steven's absence
    still left a place open, so the game showed a free slot and a
    queue at once.
    """
    season = _start_season(client, member_names=["Alice", "Steven", "Dan"], capacity=3)
    game_id = season["games"][0]["id"]
    alice_absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    bob = client.post(
        "/drop-ins", json={"player_name": "Bob", "game_id": game_id}
    ).json()
    client.post("/absences", json={"player_name": "Steven", "game_id": game_id})

    response = client.post(f"/absences/{alice_absence['id']}/cancel")

    assert response.status_code == 200
    game = next(
        g
        for g in client.get(f"/seasons/{season['id']}").json()["games"]
        if g["id"] == game_id
    )
    assert [d["player_name"] for d in game["confirmed_drop_ins"]] == ["Bob"]
    assert game["waitlist_entries"] == []
    ledger = client.get(
        f"/clubs/{season['club_id']}/players/{bob['player_id']}/ledger"
    ).json()
    assert ledger["balance"] != "0", "still playing, so still charged"


def test_cancelling_an_absence_keeps_a_named_substitute_as_a_plain_drop_in(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice", "Steven", "Dan"], capacity=3)
    game_id = season["games"][0]["id"]
    alice_absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    client.put(
        f"/absences/{alice_absence['id']}/substitute", json={"player_name": "Dave"}
    )
    client.post("/absences", json={"player_name": "Steven", "game_id": game_id})

    response = client.post(f"/absences/{alice_absence['id']}/cancel")

    assert response.status_code == 200
    assert response.json()["released_player_id"] is None
    game = next(
        g
        for g in client.get(f"/seasons/{season['id']}").json()["games"]
        if g["id"] == game_id
    )
    assert [(d["player_name"], d["covering"]) for d in game["confirmed_drop_ins"]] == [
        ("Dave", None)
    ], "no longer Alice's 代打, since Alice is playing"
    assert game["waitlist_entries"] == []


def test_cancel_absence_for_unknown_id_returns_404(client: TestClient) -> None:
    create_club(client)

    response = client.post("/absences/999999/cancel")

    assert response.status_code == 404


# --- 代打: a member's own named substitute ----------------------------------


def test_set_substitute_confirms_and_charges_the_fee(client: TestClient) -> None:
    season = _start_season(
        client, total_venue_cost="10000", member_names=["Alice"], capacity=2
    )
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()

    response = client.put(
        f"/absences/{absence['id']}/substitute",
        json={"player_name": "Dave", "gender": "male"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "confirmed"
    ledger = client.get(
        f"/clubs/{season['club_id']}/players/{body['player_id']}/ledger"
    ).json()
    assert ledger["balance"] == "-2500"  # 10000 / 2 games / capacity 2, one game


def test_set_substitute_covers_its_specific_absence_not_fifo(
    client: TestClient,
) -> None:
    """Bob's absence is recorded first — plain FIFO would refund him —
    but Alice arranged her own substitute, so her absence is the one
    settlement refunds, not Bob's.
    """
    season = _start_season(
        client, total_venue_cost="10000", member_names=["Alice", "Bob"], capacity=2
    )
    game_id = season["games"][0]["id"]
    client.post("/absences", json={"player_name": "Bob", "game_id": game_id})
    alice_absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    client.put(
        f"/absences/{alice_absence['id']}/substitute", json={"player_name": "Dave"}
    )

    settlement = client.get(f"/seasons/{season['id']}/settlement").json()
    alice = next(m for m in settlement["members"] if m["player_name"] == "Alice")
    bob = next(m for m in settlement["members"] if m["player_name"] == "Bob")

    assert alice["refund"] == "2500"
    assert bob["refund"] == "0"


def test_set_substitute_replaces_an_existing_one(client: TestClient) -> None:
    """Calling this again with a new name swaps who's covering — the
    old substitute is refunded, the new one is charged instead of
    being rejected as "already covered".
    """
    season = _start_season(
        client, total_venue_cost="10000", member_names=["Alice"], capacity=2
    )
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    dave = client.put(
        f"/absences/{absence['id']}/substitute", json={"player_name": "Dave"}
    ).json()

    response = client.put(
        f"/absences/{absence['id']}/substitute", json={"player_name": "Eve"}
    )

    assert response.status_code == 200
    eve = response.json()
    dave_ledger = client.get(
        f"/clubs/{season['club_id']}/players/{dave['player_id']}/ledger"
    ).json()
    eve_ledger = client.get(
        f"/clubs/{season['club_id']}/players/{eve['player_id']}/ledger"
    ).json()
    assert dave_ledger["balance"] == "0"  # refunded once replaced
    assert eve_ledger["balance"] == "-2500"  # now charged instead
    body = client.get(f"/seasons/{season['id']}").json()
    game = next(g for g in body["games"] if g["id"] == game_id)
    assert game["absences"] == [
        {
            "id": absence["id"],
            "player_name": "Alice",
            "covered_by": "Eve",
            "avatar_url": None,
            "filled_by": "Eve",
        }
    ]


def test_set_substitute_allowed_past_the_change_deadline(
    client: TestClient, db_session: Session
) -> None:
    """Swapping who covers an absence doesn't create the understaffed
    risk the deadline protects against — a body still fills the slot
    either way — so it's allowed even once the game is locked.
    """
    today = _today_in_taiwan().isoformat()
    season = _start_season(
        client, member_names=["Alice"], game_dates=[today], change_deadline_hours=24
    )
    game_id = season["games"][0]["id"]
    absence = AbsenceRow(
        player_id=season["member_ids"][0],
        game_id=game_id,
        recorded_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db_session.add(absence)
    db_session.commit()
    db_session.refresh(absence)

    response = client.put(
        f"/absences/{absence.id}/substitute", json={"player_name": "Dave"}
    )

    assert response.status_code == 200


def test_set_substitute_rejects_a_cancelled_absence(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    client.post(f"/absences/{absence['id']}/cancel")

    response = client.put(
        f"/absences/{absence['id']}/substitute", json={"player_name": "Dave"}
    )

    assert response.status_code == 400


def test_set_substitute_for_unknown_absence_returns_404(client: TestClient) -> None:
    create_club(client)

    response = client.put("/absences/999999/substitute", json={"player_name": "Dave"})

    assert response.status_code == 404


def test_set_substitute_sets_gender_for_a_new_player(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()

    client.put(
        f"/absences/{absence['id']}/substitute",
        json={"player_name": "Dave", "gender": "male"},
    )

    body = client.get(f"/seasons/{season['id']}").json()
    game = next(g for g in body["games"] if g["id"] == game_id)
    dave = next(d for d in game["confirmed_drop_ins"] if d["player_name"] == "Dave")
    assert dave["gender"] == "male"


def test_set_substitute_does_not_overwrite_an_existing_gender(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    # Dave needs a real identity to set his own gender below — a
    # name-only club member (see _get_or_create_player) has no way to
    # authenticate as themselves, only the organizer could act for them.
    dave = identify(client, "Dave")
    join_club(client, season["club_id"], auth_headers(dave["token"]))
    first_signup = client.post(
        "/drop-ins",
        json={"player_name": "Dave", "game_id": game_id},
        headers=auth_headers(dave["token"]),
    ).json()
    client.put(
        f"/players/{first_signup['player_id']}/gender",
        json={"gender": "male"},
        headers=auth_headers(dave["token"]),
    )
    client.post(f"/drop-ins/{first_signup['id']}/cancel")
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()

    client.put(
        f"/absences/{absence['id']}/substitute",
        json={"player_name": "Dave", "gender": "female"},
    )

    body = client.get(f"/seasons/{season['id']}").json()
    game = next(g for g in body["games"] if g["id"] == game_id)
    dave = next(d for d in game["confirmed_drop_ins"] if d["player_name"] == "Dave")
    assert dave["gender"] == "male"


def test_cancelling_a_substitute_uncovers_the_absence_and_refunds_it(
    client: TestClient,
) -> None:
    """A substitute is just a drop-in with `covers_absence_id` set, so
    the ordinary /drop-ins/{id}/cancel endpoint — deadline check
    included — is how "取消代打" actually removes coverage, with no
    special-cased endpoint needed for it.
    """
    season = _start_season(
        client, total_venue_cost="10000", member_names=["Alice"], capacity=2
    )
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    dave = client.put(
        f"/absences/{absence['id']}/substitute", json={"player_name": "Dave"}
    ).json()

    response = client.post(f"/drop-ins/{dave['id']}/cancel")

    assert response.status_code == 200
    body = client.get(f"/seasons/{season['id']}").json()
    game = next(g for g in body["games"] if g["id"] == game_id)
    assert game["absences"] == [
        {
            "id": absence["id"],
            "player_name": "Alice",
            "covered_by": None,
            "avatar_url": None,
            "filled_by": None,
        }
    ]
    dave_ledger = client.get(
        f"/clubs/{season['club_id']}/players/{dave['player_id']}/ledger"
    ).json()
    assert dave_ledger["balance"] == "0"


# --- player gender -----------------------------------------------------


def test_set_player_gender_updates_it(client: TestClient) -> None:
    alice = identify(client, "Alice")

    response = client.put(
        f"/players/{alice['id']}/gender",
        json={"gender": "female"},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 200
    assert response.json()["gender"] == "female"


def test_set_player_gender_for_someone_else_returns_403(client: TestClient) -> None:
    alice = identify(client, "Alice")
    bob = identify(client, "Bob")

    response = client.put(
        f"/players/{alice['id']}/gender",
        json={"gender": "female"},
        headers=auth_headers(bob["token"]),
    )

    assert response.status_code == 403


def test_set_player_gender_for_unknown_player_returns_404(client: TestClient) -> None:
    alice = identify(client, "Alice")

    response = client.put(
        "/players/999999/gender",
        json={"gender": "male"},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 404


def test_set_player_gender_rejects_an_invalid_value(client: TestClient) -> None:
    alice = identify(client, "Alice")

    response = client.put(
        f"/players/{alice['id']}/gender",
        json={"gender": "other"},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 422


# --- player display name ------------------------------------------------


def test_set_player_name_updates_it(client: TestClient) -> None:
    alice = identify(client, "Alice")

    response = client.put(
        f"/players/{alice['id']}/name",
        json={"name": "阿安"},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 200
    assert response.json()["name"] == "阿安"


def test_set_player_name_allows_a_collision_outside_any_shared_club(
    client: TestClient,
) -> None:
    identify(client, "Bob")
    alice = identify(client, "Alice")

    response = client.put(
        f"/players/{alice['id']}/name",
        json={"name": "Bob"},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Bob"


def test_set_player_name_disambiguates_inside_a_shared_club(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Bob"])
    alice = identify(client, "Alice")
    join_club(client, season["club_id"], auth_headers(alice["token"]))

    response = client.put(
        f"/players/{alice['id']}/name",
        json={"name": "Bob"},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Bob (2)"


def test_set_player_name_keeping_your_own_current_name_is_allowed(
    client: TestClient,
) -> None:
    alice = identify(client, "Alice")

    response = client.put(
        f"/players/{alice['id']}/name",
        json={"name": "Alice"},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Alice"


def test_set_player_name_rejects_blank(client: TestClient) -> None:
    alice = identify(client, "Alice")

    response = client.put(
        f"/players/{alice['id']}/name",
        json={"name": "   "},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 400


def test_set_player_name_for_someone_else_returns_403(client: TestClient) -> None:
    alice = identify(client, "Alice")
    bob = identify(client, "Bob")

    response = client.put(
        f"/players/{alice['id']}/name",
        json={"name": "New Name"},
        headers=auth_headers(bob["token"]),
    )

    assert response.status_code == 403


def test_set_player_name_for_unknown_player_returns_404(client: TestClient) -> None:
    alice = identify(client, "Alice")

    response = client.put(
        "/players/999999/name",
        json={"name": "New Name"},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 404


# --- LINE identity binding -------------------------------------------------


def test_identify_creates_a_new_player_for_an_unknown_line_user_id(
    client: TestClient,
) -> None:
    response = client.post(
        "/players/identify",
        json={
            "id_token": "U1",
            "display_name": "Carol",
            "picture_url": "https://example.com/carol.jpg",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "Carol"
    assert body["avatar_url"] == "https://example.com/carol.jpg"


def test_identify_returns_the_same_player_on_a_second_call(
    client: TestClient,
) -> None:
    first = client.post(
        "/players/identify",
        json={"id_token": "U1", "display_name": "Carol"},
    ).json()

    second = client.post(
        "/players/identify",
        json={"id_token": "U1", "display_name": "Carol"},
    ).json()

    assert second["id"] == first["id"]


def test_identify_never_auto_claims_an_existing_name_only_player(
    client: TestClient,
) -> None:
    """Alice was entered by name only (e.g. from a screenshot) before
    she ever opened the LIFF. Her first identify call must not silently
    guess that she's the same person and hand over that row's history —
    it should create a distinct Player instead, leaving
    reconciliation to the organizer.
    """
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]

    response = client.post(
        "/players/identify",
        json={"id_token": "U1", "display_name": "Alice"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] != alice_id
    assert body["name"] == "Alice"


def test_identify_does_not_reclaim_an_already_claimed_player(
    client: TestClient,
) -> None:
    """A different real person can happen to share a LINE display name
    with someone already bound — this must not silently hand them
    someone else's identity and ledger history. The name is only a label;
    the distinct LINE user ids remain the identities.
    """
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]
    first = client.post(
        "/players/identify", json={"id_token": "U1", "display_name": "Alice"}
    ).json()

    response = client.post(
        "/players/identify", json={"id_token": "U2", "display_name": "Alice"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] not in (alice_id, first["id"])
    assert first["name"] == "Alice"
    assert body["name"] == "Alice"


def test_identify_allows_a_name_collision_on_create(
    client: TestClient,
) -> None:
    first = client.post(
        "/players/identify", json={"id_token": "U1", "display_name": "Bob"}
    ).json()

    second = client.post(
        "/players/identify", json={"id_token": "U2", "display_name": "Bob"}
    ).json()

    assert first["name"] == "Bob"
    assert second["name"] == "Bob"
    assert second["id"] != first["id"]


def test_identify_preserves_app_name_but_syncs_avatar_on_return_visit(
    client: TestClient,
) -> None:
    first = client.post(
        "/players/identify",
        json={"id_token": "U1", "display_name": "Carol", "picture_url": "old.jpg"},
    ).json()

    response = client.post(
        "/players/identify",
        json={
            "id_token": "U1",
            "display_name": "Caroline",
            "picture_url": "new.jpg",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == first["id"]
    assert body["name"] == "Carol"
    assert body["avatar_url"] == "new.jpg"


def test_an_edited_name_survives_the_next_identify(client: TestClient) -> None:
    player = identify(client, "LINE name", token="U1")
    renamed = client.put(
        f"/players/{player['id']}/name",
        json={"name": "Roster name"},
        headers=auth_headers("U1"),
    )
    assert renamed.status_code == 200

    returned = client.post(
        "/players/identify",
        json={"id_token": "U1", "display_name": "LINE name"},
    )

    assert returned.status_code == 200
    assert returned.json()["name"] == "Roster name"


def test_join_pool_lists_club_members_not_on_the_season_roster(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.get(f"/seasons/{season['id']}/join-pool")

    # The club's organizer is a club member too (see create_club), and
    # never automatically a season member — so the pool always has at
    # least them. Check membership, not an exact list, everywhere below.
    assert response.status_code == 200
    names = [p["name"] for p in response.json()]
    assert "Carol" in names


def test_join_pool_includes_a_drop_in_signed_up_by_name(client: TestClient) -> None:
    """Signing up by name makes someone a club member too (see
    _get_or_create_player) — a past drop-in is just as valid a
    promotion candidate as someone who joined through the LINE link.
    """
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    client.post("/drop-ins", json={"player_name": "Dave", "game_id": game_id})

    response = client.get(f"/seasons/{season['id']}/join-pool")

    names = [p["name"] for p in response.json()]
    assert "Dave" in names


def test_join_pool_excludes_players_already_promoted(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))
    client.post(f"/seasons/{season['id']}/members", json={"player_name": "Carol"})

    response = client.get(f"/seasons/{season['id']}/join-pool")

    names = [p["name"] for p in response.json()]
    assert "Carol" not in names


def test_join_pool_only_shows_this_clubs_members(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    _start_season(client, member_names=["Carol"])  # a different club entirely

    response = client.get(
        f"/seasons/{season['id']}/join-pool",
        headers=auth_headers(season["organizer_token"]),
    )

    names = [p["name"] for p in response.json()]
    assert "Carol" not in names


def test_join_pool_for_unknown_season_returns_404(client: TestClient) -> None:
    create_club(client)

    response = client.get("/seasons/999999/join-pool")

    assert response.status_code == 404


# --- clubs ------------------------------------------------------------------


def test_create_club_makes_the_creator_its_organizer(client: TestClient) -> None:
    client.post("/players/identify", json={"id_token": "U1", "display_name": "Alice"})

    response = client.post(
        "/clubs", json={"name": "Tuesday Volleyball"}, headers=auth_headers("U1")
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Tuesday Volleyball"
    members = client.get(
        f"/clubs/{response.json()['id']}/members", headers=auth_headers("U1")
    ).json()
    assert members[0]["name"] == "Alice"
    assert members[0]["role"] == "organizer"


def test_create_club_without_identifying_first_returns_404(client: TestClient) -> None:
    """No /players/identify call ever happened for this token, so there's
    no Player row for get_current_player to resolve to.
    """
    response = client.post(
        "/clubs", json={"name": "A Club"}, headers=auth_headers("never-identified")
    )

    assert response.status_code == 404


def test_create_club_without_a_token_returns_401(client: TestClient) -> None:
    response = client.post("/clubs", json={"name": "A Club"})

    assert response.status_code == 401


def test_list_clubs_returns_all_clubs(client: TestClient) -> None:
    club = create_club(client, "Tuesday Volleyball")

    response = client.get("/clubs")

    assert response.status_code == 200
    assert {
        "id": club["id"],
        "name": "Tuesday Volleyball",
        "developer_view": False,
        "role": "organizer",
    } in response.json()


def test_list_club_members_shows_roles(client: TestClient) -> None:
    club = create_club(client)
    carol = identify(client, "Carol")
    join_club(client, club["id"], auth_headers(carol["token"]))

    response = client.get(f"/clubs/{club['id']}/members")

    assert response.status_code == 200
    roles = {m["name"]: m["role"] for m in response.json()}
    assert roles["Test Organizer"] == "organizer"
    assert roles["Carol"] == "member"


def test_list_club_members_for_unknown_club_returns_404(client: TestClient) -> None:
    create_club(client)  # an identified caller, so this isn't a 401

    response = client.get("/clubs/999999/members")

    assert response.status_code == 404


def test_join_club_adds_a_member(client: TestClient) -> None:
    club = create_club(client)
    carol = identify(client, "Carol")

    response = join_club(client, club["id"], auth_headers(carol["token"]))

    assert response.status_code == 200
    assert response.json()["name"] == "Carol"


def test_join_club_rejects_a_duplicate(client: TestClient) -> None:
    club = create_club(client)
    carol = identify(client, "Carol")
    join_club(client, club["id"], auth_headers(carol["token"]))

    response = join_club(client, club["id"], auth_headers(carol["token"]))

    assert response.status_code == 400


def test_join_unknown_club_returns_404(client: TestClient) -> None:
    # With a genuine token for that id: a link to a club since deleted.
    # Without one it is refused before existence is looked at (see
    # test_invites.py), so a stranger can't learn which ids exist.
    carol = identify(client, "Carol")

    response = client.post(
        "/clubs/999999/join",
        json={"invite": invite_token(999999)},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 404


# --- change deadline -----------------------------------------------------


def _member_with_login(client: TestClient, season: dict, name: str) -> dict:
    """Gives an existing roster entry a LINE identity, so a test can act
    as that member rather than as the club's organizer."""
    player = identify(client, name + " (LINE)")
    join_club(client, season["club_id"], auth_headers(player["token"]))
    roster_id = next(
        m["id"]
        for m in client.get(f"/seasons/{season['id']}").json()["members"]
        if m["name"] == name
    )
    client.post(
        f"/clubs/{season['club_id']}/players/{roster_id}/link",
        json={"line_player_id": player["id"]},
    )
    return player


def test_record_absence_rejected_past_the_change_deadline(client: TestClient) -> None:
    """For an ordinary member. The organizer is exempt — see below."""
    today = _today_in_taiwan().isoformat()
    season = _start_season(
        client, member_names=["Alice"], game_dates=[today], change_deadline_hours=24
    )
    game_id = season["games"][0]["id"]
    alice = _member_with_login(client, season, "Alice")

    response = client.post(
        "/absences",
        json={"player_name": "Alice", "game_id": game_id},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 400


def test_the_organizer_is_not_bound_by_the_change_deadline(client: TestClient) -> None:
    """Last-minute reality is exactly what the organizer has to record:
    someone drops out an hour before, a replacement turns up. Blocking
    them doesn't keep the roster accurate, it keeps it wrong.
    """
    today = _today_in_taiwan().isoformat()
    season = _start_season(
        client, member_names=["Alice"], game_dates=[today], change_deadline_hours=24
    )
    game_id = season["games"][0]["id"]

    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )
    signup = client.post("/drop-ins", json={"player_name": "Bob", "game_id": game_id})

    assert absence.status_code == 200
    assert signup.status_code == 200
    # Bob's drop-in is covering Alice's absence, and an absence someone
    # has committed to cover can't be cancelled out from under them —
    # a separate rule from the deadline, so undo the coverage first.
    assert client.post(f"/drop-ins/{signup.json()['id']}/cancel").status_code == 200
    assert client.post(f"/absences/{absence.json()['id']}/cancel").status_code == 200


def test_record_absence_allowed_within_the_change_deadline(client: TestClient) -> None:
    future = (_today_in_taiwan() + timedelta(days=10)).isoformat()
    season = _start_season(
        client, member_names=["Alice"], game_dates=[future], change_deadline_hours=24
    )
    game_id = season["games"][0]["id"]

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )

    assert response.status_code == 200


def test_sign_up_rejected_past_the_change_deadline(client: TestClient) -> None:
    today = _today_in_taiwan().isoformat()
    season = _start_season(
        client, member_names=["Alice"], game_dates=[today], change_deadline_hours=24
    )
    game_id = season["games"][0]["id"]

    bob = identify(client, "Bob")
    join_club(client, season["club_id"], auth_headers(bob["token"]))

    response = client.post(
        "/drop-ins",
        json={"player_name": bob["name"], "game_id": game_id},
        headers=auth_headers(bob["token"]),
    )

    assert response.status_code == 400


def test_game_detail_locked_reflects_the_change_deadline(client: TestClient) -> None:
    """For an ordinary member. "locked" answers "can *you* still change
    this", so it depends on who's asking — see the organizer case below.
    """
    today = _today_in_taiwan().isoformat()
    future = (_today_in_taiwan() + timedelta(days=10)).isoformat()
    season = _start_season(
        client,
        member_names=["Alice"],
        game_dates=[today, future],
        change_deadline_hours=24,
    )
    alice = _member_with_login(client, season, "Alice")

    body = client.get(
        f"/seasons/{season['id']}", headers=auth_headers(alice["token"])
    ).json()

    locked_by_date = {g["date"]: g["locked"] for g in body["games"]}
    assert locked_by_date[today] is True
    assert locked_by_date[future] is False


def test_nothing_is_locked_for_the_organizer(client: TestClient) -> None:
    today = _today_in_taiwan().isoformat()
    season = _start_season(
        client, member_names=["Alice"], game_dates=[today], change_deadline_hours=24
    )

    body = client.get(f"/seasons/{season['id']}").json()

    assert body["games"][0]["locked"] is False


def test_cancel_absence_rejected_past_the_change_deadline(
    client: TestClient, db_session: Session
) -> None:
    today = _today_in_taiwan().isoformat()
    season = _start_season(
        client, member_names=["Alice"], game_dates=[today], change_deadline_hours=24
    )
    game_id = season["games"][0]["id"]
    absence = AbsenceRow(
        player_id=season["member_ids"][0],
        game_id=game_id,
        recorded_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db_session.add(absence)
    db_session.commit()
    db_session.refresh(absence)
    alice = _member_with_login(client, season, "Alice")

    response = client.post(
        f"/absences/{absence.id}/cancel", headers=auth_headers(alice["token"])
    )

    assert response.status_code == 400


def test_cancel_drop_in_rejected_past_the_change_deadline(
    client: TestClient, db_session: Session
) -> None:
    today = _today_in_taiwan().isoformat()
    season = _start_season(
        client, member_names=["Alice"], game_dates=[today], change_deadline_hours=24
    )
    game_id = season["games"][0]["id"]
    bob = PlayerRow(name="Bob")
    db_session.add(bob)
    db_session.flush()
    drop_in = DropInRow(
        player_id=bob.id,
        game_id=game_id,
        signed_up_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db_session.add(drop_in)
    db_session.commit()
    db_session.refresh(drop_in)
    bob.line_user_id = "bob-token"
    db_session.commit()

    response = client.post(
        f"/drop-ins/{drop_in.id}/cancel", headers=auth_headers("bob-token")
    )

    assert response.status_code == 400


# --- duplicate submission guards -------------------------------------------


def test_record_absence_twice_for_the_same_game_returns_400(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    client.post("/absences", json={"player_name": "Alice", "game_id": game_id})

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )

    assert response.status_code == 400


def test_record_absence_again_after_cancelling_succeeds(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    first = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    client.post(f"/absences/{first['id']}/cancel")

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )

    assert response.status_code == 200


def test_sign_up_twice_for_the_same_game_returns_400(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    client.post("/drop-ins", json={"player_name": "Carol", "game_id": game_id})

    response = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game_id}
    )

    assert response.status_code == 400


def test_sign_up_while_already_waitlisted_returns_400(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=1)
    game_id = season["games"][0]["id"]
    client.post("/drop-ins", json={"player_name": "Carol", "game_id": game_id})

    response = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game_id}
    )

    assert response.status_code == 400


def test_set_substitute_reassigning_the_same_player_succeeds(
    client: TestClient,
) -> None:
    """Regression test for the SQLAlchemy flush-ordering bug: without an
    explicit flush between cancelling the old substitute row and adding
    the new one, the unit of work would insert the new row before the
    old one is marked cancelled, tripping the active-substitute unique
    index when both rows are for the same player and game.
    """
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    client.put(f"/absences/{absence['id']}/substitute", json={"player_name": "Dave"})

    response = client.put(
        f"/absences/{absence['id']}/substitute", json={"player_name": "Dave"}
    )

    assert response.status_code == 200


def test_set_substitute_rejects_someone_already_signed_up(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    client.post("/drop-ins", json={"player_name": "Dave", "game_id": game_id})
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()

    response = client.put(
        f"/absences/{absence['id']}/substitute", json={"player_name": "Dave"}
    )

    assert response.status_code == 400


# --- editing season settings -----------------------------------------------


def test_update_season_changes_only_the_given_fields(client: TestClient) -> None:
    season = _start_season(
        client, total_venue_cost="10000", member_names=["Alice"], capacity=18
    )

    response = client.patch(f"/seasons/{season['id']}", json={"capacity": 20})

    assert response.status_code == 200
    body = response.json()
    assert body["capacity"] == 20
    assert body["total_venue_cost"] == "10000"  # untouched


def test_update_season_can_clear_a_nullable_field_back_to_null(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"], location="晴光館")

    response = client.patch(f"/seasons/{season['id']}", json={"location": None})

    assert response.status_code == 200
    assert response.json()["location"] is None


def test_update_season_rejects_venue_cost_change_once_settled(
    client: TestClient,
) -> None:
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice"]
    )
    client.post(f"/seasons/{season['id']}/settle")

    response = client.patch(
        f"/seasons/{season['id']}", json={"total_venue_cost": "20000"}
    )

    assert response.status_code == 400


def test_update_season_allows_non_cost_changes_once_settled(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"])
    client.post(f"/seasons/{season['id']}/settle")

    response = client.patch(f"/seasons/{season['id']}", json={"location": "新場地"})

    assert response.status_code == 200
    assert response.json()["location"] == "新場地"


def test_update_season_for_an_unknown_season_returns_404(client: TestClient) -> None:
    create_club(client)

    response = client.patch("/seasons/999999", json={"capacity": 20})

    assert response.status_code == 404


# --- member management -------------------------------------------------


def test_add_member_joins_the_season(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])

    response = client.post(
        f"/seasons/{season['id']}/members", json={"player_name": "Bob"}
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Bob"
    body = client.get(f"/seasons/{season['id']}").json()
    assert {m["name"] for m in body["members"]} == {"Alice", "Bob"}


def test_add_member_reuses_an_existing_player_by_name(client: TestClient) -> None:
    club = create_club(client)
    first_season = _start_season(client, member_names=["Alice"], club_id=club["id"])
    second_season = _start_season(client, member_names=["Carol"], club_id=club["id"])

    response = client.post(
        f"/seasons/{second_season['id']}/members", json={"player_name": "Alice"}
    )

    assert response.json()["id"] == first_season["member_ids"][0]


def test_add_member_creates_a_distinct_player_in_a_different_club(
    client: TestClient,
) -> None:
    first_season = _start_season(client, member_names=["Alice"])
    second_season = _start_season(client, member_names=["Carol"])

    response = client.post(
        f"/seasons/{second_season['id']}/members", json={"player_name": "Alice"}
    )

    assert response.json()["id"] != first_season["member_ids"][0]


def test_add_member_rejects_a_duplicate(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])

    response = client.post(
        f"/seasons/{season['id']}/members", json={"player_name": "Alice"}
    )

    assert response.status_code == 400


def test_add_member_rejects_once_settled(client: TestClient) -> None:
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice"]
    )
    client.post(f"/seasons/{season['id']}/settle")

    response = client.post(
        f"/seasons/{season['id']}/members", json={"player_name": "Bob"}
    )

    assert response.status_code == 400


def test_add_member_for_an_unknown_season_returns_404(client: TestClient) -> None:
    create_club(client)

    response = client.post("/seasons/999999/members", json={"player_name": "Bob"})

    assert response.status_code == 404


def test_remove_member_leaves_the_season(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice", "Bob"])
    bob_id = next(
        m["id"]
        for m in client.get(f"/seasons/{season['id']}").json()["members"]
        if m["name"] == "Bob"
    )

    response = client.delete(f"/seasons/{season['id']}/members/{bob_id}")

    assert response.status_code == 204
    body = client.get(f"/seasons/{season['id']}").json()
    assert {m["name"] for m in body["members"]} == {"Alice"}


def test_remove_member_rejects_once_settled(client: TestClient) -> None:
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice", "Bob"]
    )
    bob_id = next(
        m["id"]
        for m in client.get(f"/seasons/{season['id']}").json()["members"]
        if m["name"] == "Bob"
    )
    client.post(f"/seasons/{season['id']}/settle")

    response = client.delete(f"/seasons/{season['id']}/members/{bob_id}")

    assert response.status_code == 400


def test_remove_member_not_in_the_season_returns_404(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    other_season = _start_season(client, member_names=["Carol"])
    carol_id = other_season["member_ids"][0]

    response = client.delete(
        f"/seasons/{season['id']}/members/{carol_id}",
        headers=auth_headers(season["organizer_token"]),
    )

    assert response.status_code == 404


def test_remove_member_for_an_unknown_season_returns_404(client: TestClient) -> None:
    create_club(client)

    response = client.delete("/seasons/999999/members/1")

    assert response.status_code == 404


# --- authorization -----------------------------------------------------
#
# Every domain test above runs as the club's organizer by default (see
# factories.create_club) because the organizer can act on anyone in
# their club, so acting as them preserves whatever behavior those tests
# actually care about. These tests are the ones that would catch it if
# that safety net had holes: a non-organizer member doing something
# only the organizer should be able to, or acting for someone who isn't
# them.


def test_missing_token_is_rejected(client: TestClient) -> None:
    response = client.post("/clubs", json={"name": "A Club"})

    assert response.status_code == 401


def test_unidentified_token_is_rejected(client: TestClient) -> None:
    """A syntactically fine bearer token that never went through
    /players/identify — there's no Player row for it to resolve to.
    """
    response = client.post(
        "/clubs",
        json={"name": "A Club"},
        headers=auth_headers("nobody-called-identify"),
    )

    assert response.status_code == 404


def test_a_member_cannot_start_a_season(client: TestClient) -> None:
    club = create_club(client)
    carol = identify(client, "Carol")
    join_club(client, club["id"], auth_headers(carol["token"]))

    response = client.post(
        f"/clubs/{club['id']}/seasons",
        json={
            "total_venue_cost": "10000",
            "game_dates": ["2026-08-18"],
            "member_names": ["Carol"],
        },
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_a_member_cannot_add_a_season_member(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        f"/seasons/{season['id']}/members",
        json={"player_name": "Dave"},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_a_member_cannot_remove_a_season_member(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice", "Bob"])
    bob_id = season["member_ids"][1]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.delete(
        f"/seasons/{season['id']}/members/{bob_id}",
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_a_member_cannot_update_season_settings(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.patch(
        f"/seasons/{season['id']}",
        json={"capacity": 20},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_a_member_cannot_cancel_a_game(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        f"/games/{game_id}/cancel",
        json={"refunded": True},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_a_member_cannot_view_the_join_pool(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.get(
        f"/seasons/{season['id']}/join-pool", headers=auth_headers(carol["token"])
    )

    assert response.status_code == 403


def test_a_member_cannot_view_the_settlement(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.get(
        f"/seasons/{season['id']}/settlement", headers=auth_headers(carol["token"])
    )

    assert response.status_code == 403


def test_a_member_cannot_settle_the_season(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        f"/seasons/{season['id']}/settle", headers=auth_headers(carol["token"])
    )

    assert response.status_code == 403


def test_a_member_cannot_record_a_payment_for_someone(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        f"/clubs/{season['club_id']}/players/{alice_id}/payments",
        json={"amount": "100"},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_a_member_can_record_their_own_absence(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))
    client.post(
        f"/seasons/{season['id']}/members",
        json={"player_name": "Carol"},
    )  # organizer promotes her (persistent header is still the organizer's)

    response = client.post(
        "/absences",
        json={"player_name": "Carol", "game_id": game_id},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 200


def test_a_member_cannot_record_an_absence_for_someone_else(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice", "Bob"])
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        "/absences",
        json={"player_name": "Bob", "game_id": game_id},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_a_member_can_sign_up_themselves_as_a_drop_in(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    # Joining the club first matters: _get_or_create_player resolves a
    # name to a club member, so without this "Carol" would resolve to a
    # brand new player rather than the one just identified.
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        "/drop-ins",
        json={"player_name": "Carol", "game_id": game_id},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 200


def test_a_non_member_cannot_sign_anyone_up(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")  # never joined this club

    response = client.post(
        "/drop-ins",
        json={"player_name": "A Stranger", "game_id": game_id},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_a_member_can_bring_a_guest_who_has_no_account(client: TestClient) -> None:
    # "+1, I'm bringing a friend" — the friend isn't in LINE and can't
    # tap anything, so the member bringing them signs them up.
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        "/drop-ins",
        json={"player_name": "Carol's Friend", "game_id": game_id},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 200


def test_a_member_cannot_sign_up_someone_who_has_an_account(client: TestClient) -> None:
    # A drop-in costs money. Somebody who can speak for themselves has
    # to be the one who commits to it.
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    club_id = season["club_id"]
    carol = identify(client, "Carol")
    dave = identify(client, "Dave")
    for player in (carol, dave):
        join_club(client, club_id, auth_headers(player["token"]))

    response = client.post(
        "/drop-ins",
        json={"player_name": "Dave", "game_id": game_id},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_the_organizer_can_still_sign_up_anyone(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    dave = identify(client, "Dave")
    join_club(client, season["club_id"], auth_headers(dave["token"]))

    # client.headers still carries the organizer's token (see create_club).
    response = client.post(
        "/drop-ins", json={"player_name": "Dave", "game_id": game_id}
    )

    assert response.status_code == 200


def test_a_member_can_cancel_their_own_drop_in(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))
    signup = client.post(
        "/drop-ins",
        json={"player_name": "Carol", "game_id": game_id},
        headers=auth_headers(carol["token"]),
    ).json()

    response = client.post(
        f"/drop-ins/{signup['id']}/cancel", headers=auth_headers(carol["token"])
    )

    assert response.status_code == 200


def test_a_member_cannot_cancel_someone_elses_drop_in(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    signup = client.post(
        "/drop-ins", json={"player_name": "Dave", "game_id": game_id}
    ).json()  # organizer signs Dave up
    carol = identify(client, "Carol")

    response = client.post(
        f"/drop-ins/{signup['id']}/cancel", headers=auth_headers(carol["token"])
    )

    assert response.status_code == 403


def test_a_member_can_view_their_own_ledger(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.get(
        f"/clubs/{season['club_id']}/players/{carol['id']}/ledger",
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 200


def test_a_member_cannot_view_someone_elses_ledger(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.get(
        f"/clubs/{season['club_id']}/players/{alice_id}/ledger",
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_the_organizer_can_view_any_members_ledger(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]

    response = client.get(
        f"/clubs/{season['club_id']}/players/{alice_id}/ledger"
    )  # persistent header is still the organizer's

    assert response.status_code == 200


def test_a_stranger_cannot_join_a_club_as_someone_they_are_not(
    client: TestClient,
) -> None:
    """/clubs/{id}/join has no player_id in its body any more — the only
    identity it can act as is the verified caller's own.
    """
    club = create_club(client)
    carol = identify(client, "Carol")

    response = client.post(
        f"/clubs/{club['id']}/join",
        # An invite, so the request gets past the door; and a player_id,
        # which the route has no field for and must ignore.
        json={"invite": invite_token(club["id"]), "player_id": 999999},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Carol"  # the body's player_id was ignored


# --- a player's own club list --------------------------------------------


def test_list_player_clubs_spans_multiple_clubs_with_roles(client: TestClient) -> None:
    club_a = create_club(client, name="Club A")
    alice = identify(client, "Alice")
    join_club(client, club_a["id"], auth_headers(alice["token"]))
    club_b = create_club(client, name="Club B")
    join_club(client, club_b["id"], auth_headers(alice["token"]))

    response = client.get(
        f"/players/{alice['id']}/clubs", headers=auth_headers(alice["token"])
    )

    assert response.status_code == 200
    body = response.json()
    assert {c["name"]: c["role"] for c in body} == {
        "Club A": "member",
        "Club B": "member",
    }


def test_list_player_clubs_includes_organizer_role(client: TestClient) -> None:
    club = create_club(client)

    response = client.get(
        f"/players/{club['organizer_id']}/clubs",
        headers=auth_headers(club["organizer_token"]),
    )

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": club["id"],
            "name": club["name"],
            "role": "organizer",
            "wants_fixed_membership": None,
            "status": "active",
            "pending_count": 0,
            "balance": "0",
        }
    ]


def test_list_player_clubs_for_someone_else_returns_403(client: TestClient) -> None:
    alice = identify(client, "Alice")
    bob = identify(client, "Bob")

    response = client.get(
        f"/players/{alice['id']}/clubs", headers=auth_headers(bob["token"])
    )

    assert response.status_code == 403


def test_list_player_clubs_carries_the_balance_the_ledger_reports(
    client: TestClient,
) -> None:
    # The money screen shows every club at once, so the figure has to
    # travel with the club list. What it must never do is disagree with
    # the per-club ledger behind it — one screen saying you owe $5,000
    # and the next saying $4,800 destroys trust in both. Compared as
    # Decimal rather than as text: this sums in SQL while the ledger sums
    # in Python, so the two can differ in scale ("-5000" vs "-5000.00")
    # while being the same money, and the scale is not what matters.
    season = _start_season(client, member_names=["Alice"], capacity=2)
    alice = identify(client, "Alice's account")
    join_club(client, season["club_id"], auth_headers(alice["token"]))
    roster_id = season["member_ids"][0]
    client.post(
        f"/clubs/{season['club_id']}/players/{roster_id}/link",
        json={"line_player_id": alice["id"]},
    )

    # Linking hands the LINE identity to the roster row and deletes the
    # row it came from, so Alice now *is* the player the season fee was
    # charged to. Asking as alice["id"] would read a player that no
    # longer exists.
    body = client.get(
        f"/players/{roster_id}/clubs", headers=auth_headers(alice["token"])
    ).json()
    ledger = client.get(
        f"/clubs/{season['club_id']}/players/{roster_id}/ledger",
        headers=auth_headers(alice["token"]),
    ).json()

    assert len(body) == 1
    assert Decimal(body[0]["balance"]) == Decimal(ledger["balance"])
    assert Decimal(body[0]["balance"]) != 0, (
        "a zero here would pass for the wrong reason"
    )


def test_list_player_clubs_keeps_each_clubs_money_separate(
    client: TestClient,
) -> None:
    # Balances never flow between clubs (docs/billing-rules.md, "Ledger"),
    # so one club's season fee must not show up against another's row.
    owing = _start_season(client, member_names=["Alice"], capacity=2)
    alice = identify(client, "Alice's account")
    join_club(client, owing["club_id"], auth_headers(alice["token"]))
    roster_id = owing["member_ids"][0]
    client.post(
        f"/clubs/{owing['club_id']}/players/{roster_id}/link",
        json={"line_player_id": alice["id"]},
    )
    quiet = create_club(client, name="Nothing Owed Here")
    join_club(client, quiet["id"], auth_headers(alice["token"]))

    body = client.get(
        f"/players/{roster_id}/clubs", headers=auth_headers(alice["token"])
    ).json()

    by_club = {c["id"]: Decimal(c["balance"]) for c in body}
    assert by_club[owing["club_id"]] < 0
    assert by_club[quiet["id"]] == 0


# --- club-scoped reads ---------------------------------------------------
#
# These four reads were public until they weren't: between them they
# expose every member's name, gender and LINE profile picture, who took
# leave, who dropped in, and what a game costs. The design rules say a club
# never sees another club's members, seasons or books.


def test_a_stranger_cannot_read_a_clubs_members(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    stranger = identify(client, "Stranger")

    response = client.get(
        f"/clubs/{season['club_id']}/members",
        headers=auth_headers(stranger["token"]),
    )

    assert response.status_code == 403


def test_a_stranger_cannot_list_a_clubs_seasons(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    stranger = identify(client, "Stranger")

    response = client.get(
        f"/clubs/{season['club_id']}/seasons",
        headers=auth_headers(stranger["token"]),
    )

    assert response.status_code == 403


def test_a_stranger_cannot_read_a_season(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    stranger = identify(client, "Stranger")

    response = client.get(
        f"/seasons/{season['id']}", headers=auth_headers(stranger["token"])
    )

    assert response.status_code == 403


def test_these_reads_are_rejected_without_any_identity(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])

    for path in (
        "/clubs",
        f"/clubs/{season['club_id']}/members",
        f"/clubs/{season['club_id']}/seasons",
        f"/seasons/{season['id']}",
    ):
        response = client.get(path, headers={"Authorization": ""})
        assert response.status_code == 401, path


def test_list_clubs_returns_only_your_own(client: TestClient) -> None:
    mine = create_club(client, name="Mine")
    my_token = mine["organizer_token"]
    create_club(client, name="Someone Else's")  # a different organizer

    body = client.get("/clubs", headers=auth_headers(my_token)).json()

    assert [c["name"] for c in body] == ["Mine"]


def test_a_club_member_can_read_the_club(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.get(
        f"/seasons/{season['id']}", headers=auth_headers(carol["token"])
    )

    assert response.status_code == 200


def test_a_club_cannot_be_read_by_somebody_outside_it(
    client: TestClient,
) -> None:
    """A club's name by its id is for its members, or anybody could list
    every club by trying ids in order. The invite prompt, which needs a
    name before joining, reads GET /invites/{token} — see test_invites.py."""
    club = create_club(client, name="晴光館")
    stranger = identify(client, "Stranger")

    response = client.get(
        f"/clubs/{club['id']}", headers=auth_headers(stranger["token"])
    )

    assert response.status_code == 403
    assert "晴光館" not in response.text


# --- deleting things -----------------------------------------------------
#
# Test clubs and mistaken seasons need to be removable, but settled books
# do not: the design rules want every data change auditable, and destroying
# finished accounts is the one change that can't be.


def test_delete_season_removes_it_and_its_games(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])

    response = client.delete(f"/seasons/{season['id']}")

    assert response.status_code == 204
    assert client.get(f"/seasons/{season['id']}").status_code == 404
    assert client.get(f"/clubs/{season['club_id']}/seasons").json() == []


def test_delete_season_clears_the_fees_it_charged(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]
    before = client.get(f"/clubs/{season['club_id']}/players/{alice_id}/ledger").json()
    assert before["entries"], "the season fee should have been charged up front"

    client.delete(f"/seasons/{season['id']}")

    after = client.get(f"/clubs/{season['club_id']}/players/{alice_id}/ledger").json()
    assert after["entries"] == []
    assert after["balance"] == "0"


def test_delete_season_rejects_a_settled_one(client: TestClient) -> None:
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice"]
    )
    client.post(f"/seasons/{season['id']}/settle")

    response = client.delete(f"/seasons/{season['id']}")

    assert response.status_code == 400


def test_delete_season_rejects_one_somebody_has_paid_into(
    client: TestClient,
) -> None:
    # The fee charges go with the season; cash the organizer received
    # must not, so a season with a payment on it cannot be deleted.
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]
    client.post(
        f"/clubs/{season['club_id']}/players/{alice_id}/payments",
        json={"amount": "500", "season_id": season["id"]},
    )

    response = client.delete(f"/seasons/{season['id']}")

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "This season has payments recorded — it can't be deleted"
    )
    ledger = client.get(f"/clubs/{season['club_id']}/players/{alice_id}/ledger")
    assert any(e["entry_type"] == "payment" for e in ledger.json()["entries"])


def test_a_member_cannot_delete_a_season(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.delete(
        f"/seasons/{season['id']}", headers=auth_headers(carol["token"])
    )

    assert response.status_code == 403


def test_delete_club_removes_its_seasons_too(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])

    response = client.delete(f"/clubs/{season['club_id']}")

    assert response.status_code == 204
    assert client.get("/clubs").json() == []
    assert client.get(f"/seasons/{season['id']}").status_code == 404


def test_delete_club_rejects_when_a_season_is_settled(client: TestClient) -> None:
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice"]
    )
    client.post(f"/seasons/{season['id']}/settle")

    response = client.delete(f"/clubs/{season['club_id']}")

    assert response.status_code == 400


def test_delete_club_keeps_the_players_themselves(client: TestClient) -> None:
    """A Player is global and outlives any one club."""
    club = create_club(client)
    alice = identify(client, "Alice")
    join_club(client, club["id"], auth_headers(alice["token"]))

    client.delete(f"/clubs/{club['id']}")

    still_there = client.put(
        f"/players/{alice['id']}/gender",
        json={"gender": "female"},
        headers=auth_headers(alice["token"]),
    )
    assert still_there.status_code == 200


def test_remove_club_member_takes_them_out_of_the_club(client: TestClient) -> None:
    club = create_club(client)
    carol = identify(client, "Carol")
    join_club(client, club["id"], auth_headers(carol["token"]))

    response = client.delete(f"/clubs/{club['id']}/members/{carol['id']}")

    assert response.status_code == 204
    assert [m["name"] for m in client.get(f"/clubs/{club['id']}/members").json()] == [
        "Test Organizer"
    ]


def test_remove_club_member_refuses_while_they_are_on_a_roster(
    client: TestClient,
) -> None:
    """Their season membership drives everyone's share; that removal has
    to go through the season endpoint, which corrects the charges."""
    season = _start_season(client, member_names=["Alice", "Bob"])
    bob_id = season["member_ids"][1]

    response = client.delete(f"/clubs/{season['club_id']}/members/{bob_id}")

    assert response.status_code == 400


def test_remove_club_member_refuses_the_last_organizer(client: TestClient) -> None:
    club = create_club(client)

    response = client.delete(f"/clubs/{club['id']}/members/{club['organizer_id']}")

    assert response.status_code == 400


def test_an_organizer_can_set_gender_for_someone_with_no_line_account(
    client: TestClient,
) -> None:
    """Alice was typed in by hand, so she has no way to open the app and
    set this herself, and the roster's male/female count would never be
    right without it."""
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]

    response = client.put(f"/players/{alice_id}/gender", json={"gender": "female"})

    assert response.status_code == 200
    assert response.json()["gender"] == "female"


def test_an_organizer_may_set_gender_for_a_member_with_a_line_account(
    client: TestClient,
) -> None:
    """Anyone who can open the app owns their own profile, with one
    exception: the roster's male/female split is what a night gets
    planned around, and a member who never filled theirs in would leave
    it wrong with no way for the organizer to put it right.

    Renaming is not part of the exception; the test below refuses it.
    """
    club = create_club(client)
    carol = identify(client, "Carol")
    join_club(client, club["id"], auth_headers(carol["token"]))

    response = client.put(f"/players/{carol['id']}/gender", json={"gender": "female"})

    assert response.status_code == 200
    assert response.json()["gender"] == "female"


def test_a_stranger_cannot_set_gender_for_an_accountless_player(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"])
    alice_id = season["member_ids"][0]
    stranger = identify(client, "Stranger")

    response = client.put(
        f"/players/{alice_id}/gender",
        json={"gender": "female"},
        headers=auth_headers(stranger["token"]),
    )

    assert response.status_code == 403


# --- linking a LINE account to a roster entry ----------------------------
#
# The organizer types someone in before they've ever opened the app, then
# that person logs in and identify_player — which never guesses identity
# from a name — creates a second row for them. This is the manual
# reconciliation the docstring there always promised.


def test_link_moves_the_line_identity_onto_the_roster_entry(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["陳品妍"])
    typed_in_id = season["member_ids"][0]
    with_line = identify(client, "陳品妍")
    join_club(client, season["club_id"], auth_headers(with_line["token"]))

    response = client.post(
        f"/clubs/{season['club_id']}/players/{typed_in_id}/link",
        json={"line_player_id": with_line["id"]},
    )

    assert response.status_code == 200
    assert response.json()["linked"] is True
    members = client.get(f"/clubs/{season['club_id']}/members").json()
    assert [m["id"] for m in members if m["name"].startswith("陳品妍")] == [typed_in_id]


def test_link_keeps_the_roster_entrys_ledger(client: TestClient) -> None:
    """The whole point of merging onto the typed-in row: it already owns
    the season fee, and that history has to survive."""
    season = _start_season(client, member_names=["陳品妍"])
    typed_in_id = season["member_ids"][0]
    before = client.get(
        f"/clubs/{season['club_id']}/players/{typed_in_id}/ledger"
    ).json()["balance"]
    with_line = identify(client, "陳品妍")
    join_club(client, season["club_id"], auth_headers(with_line["token"]))

    client.post(
        f"/clubs/{season['club_id']}/players/{typed_in_id}/link",
        json={"line_player_id": with_line["id"]},
    )

    after = client.get(
        f"/clubs/{season['club_id']}/players/{typed_in_id}/ledger"
    ).json()
    assert after["balance"] == before


def test_after_linking_that_person_can_act_as_themselves(client: TestClient) -> None:
    season = _start_season(client, member_names=["陳品妍"])
    typed_in_id = season["member_ids"][0]
    with_line = identify(client, "陳品妍")
    join_club(client, season["club_id"], auth_headers(with_line["token"]))
    client.post(
        f"/clubs/{season['club_id']}/players/{typed_in_id}/link",
        json={"line_player_id": with_line["id"]},
    )

    # Their token now resolves to the roster entry, so recording their own
    # absence is a self-action rather than something only the organizer can do.
    response = client.post(
        "/absences",
        json={"player_name": "陳品妍", "game_id": season["games"][0]["id"]},
        headers=auth_headers(with_line["token"]),
    )

    assert response.status_code == 200


def test_link_carries_over_the_guests_that_account_signed_up(
    client: TestClient,
) -> None:
    """Somebody brings a friend, and only afterwards does the organizer
    say which roster entry that account is.

    The guest's signup records who brought them, and that pointed at the
    row this endpoint deletes — so the delete hit a foreign key, returned
    a 500, and reached the browser as a CORS error, because a crash
    carries no headers. The guest is theirs either way: linking says the
    two rows are the same person.
    """
    season = _start_season(client, member_names=["陳品妍"])
    typed_in_id = season["member_ids"][0]
    # Their LINE name is not the name on the roster, so they were let in as
    # somebody new.
    with_line = identify(client, "品妍")
    join_club(client, season["club_id"], auth_headers(with_line["token"]))
    client.post(
        f"/games/{season['games'][0]['id']}/drop-ins",
        json={"people": [{"player_name": "朋友", "gender": "female"}]},
        headers=auth_headers(with_line["token"]),
    )

    response = client.post(
        f"/clubs/{season['club_id']}/players/{typed_in_id}/link",
        json={"line_player_id": with_line["id"]},
    )

    assert response.status_code == 200, response.text
    balances = client.get(
        f"/clubs/{season['club_id']}/balances?season_id={season['id']}"
    ).json()
    brought = [row for row in balances if row["brought_by"] is not None]
    assert [row["brought_by"] for row in brought] == ["陳品妍"], (
        "the guest is still collected from them"
    )


def test_link_refuses_when_the_line_account_has_its_own_history(
    client: TestClient,
) -> None:
    """Deleting it would destroy real records — the duplicate to remove
    is the roster entry, not this one."""
    season = _start_season(client, member_names=["陳品妍"])
    typed_in_id = season["member_ids"][0]
    with_line = identify(client, "陳品妍")
    join_club(client, season["club_id"], auth_headers(with_line["token"]))
    client.post(
        f"/clubs/{season['club_id']}/players/{with_line['id']}/payments",
        json={"amount": "100"},
    )

    response = client.post(
        f"/clubs/{season['club_id']}/players/{typed_in_id}/link",
        json={"line_player_id": with_line["id"]},
    )

    assert response.status_code == 400


def test_link_refuses_an_already_linked_roster_entry(client: TestClient) -> None:
    club = create_club(client)
    alice = identify(client, "Alice")
    join_club(client, club["id"], auth_headers(alice["token"]))
    bob = identify(client, "Bob")
    join_club(client, club["id"], auth_headers(bob["token"]))

    response = client.post(
        f"/clubs/{club['id']}/players/{alice['id']}/link",
        json={"line_player_id": bob["id"]},
    )

    assert response.status_code == 400


def test_a_member_cannot_link_players(client: TestClient) -> None:
    season = _start_season(client, member_names=["陳品妍"])
    typed_in_id = season["member_ids"][0]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        f"/clubs/{season['club_id']}/players/{typed_in_id}/link",
        json={"line_player_id": carol["id"]},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


# --- what a newcomer says they are ---------------------------------------
#
# Claiming to be a fixed member queues you for the organizer rather than
# putting you on a roster: a season fee is a real obligation, and who
# owes what is the organizer's call. Saying you're not opens drop-in
# signups straight away, which commit you one game at a time.


def test_a_newcomer_starts_with_no_stated_intent(client: TestClient) -> None:
    club = create_club(client)
    carol = identify(client, "Carol")
    client.post(
        f"/clubs/{club['id']}/join",
        json={"invite": invite_token(club["id"])},
        headers=auth_headers(carol["token"]),
    )

    body = client.get(
        f"/players/{carol['id']}/clubs", headers=auth_headers(carol["token"])
    ).json()

    assert body[0]["wants_fixed_membership"] is None
    assert body[0]["status"] == "pending"


def test_saying_you_are_a_fixed_member_does_not_put_you_on_a_roster(
    client: TestClient,
) -> None:
    """It only queues them — being on the roster is what a season fee is
    charged against, and that stays the organizer's decision."""
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.put(
        f"/clubs/{season['club_id']}/members/me/intent",
        json={"wants_fixed_membership": True},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 200
    assert response.json()["wants_fixed_membership"] is True
    members = client.get(f"/seasons/{season['id']}").json()["members"]
    assert "Carol" not in [m["name"] for m in members]
    ledger = client.get(
        f"/clubs/{season['club_id']}/players/{carol['id']}/ledger",
        headers=auth_headers(carol["token"]),
    ).json()
    assert ledger["balance"] == "0", "stating an intention must never charge anyone"


def test_the_organizer_sees_who_is_waiting(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))
    client.put(
        f"/clubs/{season['club_id']}/members/me/intent",
        json={"wants_fixed_membership": True},
        headers=auth_headers(carol["token"]),
    )

    members = client.get(f"/clubs/{season['club_id']}/members").json()

    carol_row = next(m for m in members if m["name"] == "Carol")
    assert carol_row["wants_fixed_membership"] is True


def test_intent_can_be_changed_later(client: TestClient) -> None:
    club = create_club(client)
    carol = identify(client, "Carol")
    join_club(client, club["id"], auth_headers(carol["token"]))

    for value in (False, True, False):
        response = client.put(
            f"/clubs/{club['id']}/members/me/intent",
            json={"wants_fixed_membership": value},
            headers=auth_headers(carol["token"]),
        )
        assert response.json()["wants_fixed_membership"] is value


def test_intent_needs_you_to_be_in_the_club(client: TestClient) -> None:
    club = create_club(client)
    stranger = identify(client, "Stranger")

    response = client.put(
        f"/clubs/{club['id']}/members/me/intent",
        json={"wants_fixed_membership": True},
        headers=auth_headers(stranger["token"]),
    )

    assert response.status_code == 403


def test_the_join_pool_shows_who_asked_to_be_a_fixed_member(
    client: TestClient,
) -> None:
    """The pool is the organizer's queue; a request they can't see is a
    person left waiting."""
    season = _start_season(client, member_names=["Alice"])
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))
    client.put(
        f"/clubs/{season['club_id']}/members/me/intent",
        json={"wants_fixed_membership": True},
        headers=auth_headers(carol["token"]),
    )
    dave = identify(client, "Dave")
    join_club(client, season["club_id"], auth_headers(dave["token"]))
    client.put(
        f"/clubs/{season['club_id']}/members/me/intent",
        json={"wants_fixed_membership": False},
        headers=auth_headers(dave["token"]),
    )

    pool = client.get(f"/seasons/{season['id']}/join-pool").json()

    by_name = {p["name"]: p for p in pool}
    assert by_name["Carol"]["wants_fixed_membership"] is True
    assert by_name["Dave"]["wants_fixed_membership"] is False


# --- reporting a problem ---------------------------------------------------
#
# Stored for the developer to read, not pushed over LINE: a push per
# report, two with a screenshot, would come out of the same 200 a month
# the notifications need.

_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _developer(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The one person who may read reports — named by an environment
    variable, not a role anybody could be granted through the app."""
    dev = identify(client, "Developer")
    monkeypatch.setenv("DEVELOPER_LINE_USER_ID", dev["token"])
    return dev


def test_a_report_is_kept_with_its_context_for_the_developer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What makes a report actionable is who and where, which the page
    attaches rather than asking someone to type."""
    dev = _developer(client, monkeypatch)
    club = create_club(client, name="晴光館")
    alice = identify(client, "Alice")

    sent = client.post(
        "/reports",
        json={
            "message": "帳務頁的金額不對",
            "page": "organizer-ledger.html",
            "user_agent": "iPhone LINE",
            "club_id": club["id"],
        },
        headers=auth_headers(alice["token"]),
    )
    listed = client.get("/reports", headers=auth_headers(dev["token"])).json()

    assert sent.status_code == 204
    assert len(listed) == 1
    report = listed[0]
    assert report["message"] == "帳務頁的金額不對"
    assert "Alice" in report["reporter"]
    assert report["club"] == "晴光館"
    assert report["page"] == "organizer-ledger.html"
    assert report["read"] is False


def test_reporting_sends_nothing_over_line(client: TestClient) -> None:
    # Not merely "doesn't call it": the module no longer holds the LINE
    # client at all, so nothing can quietly start pushing again.
    assert not hasattr(reports, "line_client")
    assert not hasattr(reports, "push_to_user")


def test_a_report_is_accepted_even_when_nobody_can_read_it_yet(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Sending must not depend on the reading side being configured. A
    # report kept until somebody sets the variable is better than one
    # refused and lost.
    monkeypatch.delenv("DEVELOPER_LINE_USER_ID", raising=False)
    alice = identify(client, "Alice")

    response = client.post(
        "/reports", json={"message": "壞掉了"}, headers=auth_headers(alice["token"])
    )

    assert response.status_code == 204


def test_an_empty_report_is_refused(client: TestClient) -> None:
    alice = identify(client, "Alice")

    response = client.post(
        "/reports", json={"message": "   "}, headers=auth_headers(alice["token"])
    )

    assert response.status_code == 400


def test_reporting_requires_an_identity(client: TestClient) -> None:
    response = client.post(
        "/reports", json={"message": "壞掉了"}, headers={"Authorization": ""}
    )

    assert response.status_code == 401


def test_only_the_developer_can_read_reports(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Reports name people, clubs and what went wrong for them. An
    # organizer is not the developer, whatever club they run.
    _developer(client, monkeypatch)
    create_club(client)
    alice = identify(client, "Alice")

    as_member = client.get("/reports", headers=auth_headers(alice["token"]))
    as_organizer = client.get("/reports")

    assert as_member.status_code == 403
    assert as_organizer.status_code == 403


def test_reading_reports_fails_closed_when_no_developer_is_set(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unset means nobody can read them, never that everybody can — the
    # same rule as the invite secret.
    monkeypatch.delenv("DEVELOPER_LINE_USER_ID", raising=False)
    alice = identify(client, "Alice")

    response = client.get("/reports", headers=auth_headers(alice["token"]))

    assert response.status_code == 503


def test_reports_can_be_marked_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev = _developer(client, monkeypatch)
    alice = identify(client, "Alice")
    client.post(
        "/reports", json={"message": "一"}, headers=auth_headers(alice["token"])
    )

    marked = client.post("/reports/read", headers=auth_headers(dev["token"]))
    listed = client.get("/reports", headers=auth_headers(dev["token"])).json()

    assert marked.status_code == 204
    assert [r["read"] for r in listed] == [True]


def test_nobody_but_the_developer_can_mark_reports_read(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _developer(client, monkeypatch)
    alice = identify(client, "Alice")

    response = client.post("/reports/read", headers=auth_headers(alice["token"]))

    assert response.status_code == 403


def test_a_screenshot_is_kept_and_only_the_developer_can_see_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing outside the app needs to fetch a screenshot, and one can
    show somebody's name and balance."""
    dev = _developer(client, monkeypatch)
    alice = identify(client, "Alice")
    client.post(
        "/reports",
        json={"message": "畫面壞了", "screenshot": _PNG},
        headers=auth_headers(alice["token"]),
    )
    report = client.get("/reports", headers=auth_headers(dev["token"])).json()[0]

    as_developer = client.get(
        f"/reports/{report['id']}/image", headers=auth_headers(dev["token"])
    )
    as_reporter = client.get(
        f"/reports/{report['id']}/image", headers=auth_headers(alice["token"])
    )
    anonymous = client.get(
        f"/reports/{report['id']}/image", headers={"Authorization": ""}
    )

    assert report["has_screenshot"] is True
    assert as_developer.status_code == 200
    assert as_developer.headers["content-type"] == "image/png"
    assert as_reporter.status_code == 403
    assert anonymous.status_code == 401


def test_a_screenshot_that_is_not_an_image_is_refused(client: TestClient) -> None:
    alice = identify(client, "Alice")

    response = client.post(
        "/reports",
        json={"message": "x", "screenshot": "data:text/html;base64,PHNjcmlwdD4="},
        headers=auth_headers(alice["token"]),
    )

    assert response.status_code == 400


def test_an_unknown_screenshot_is_a_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev = _developer(client, monkeypatch)

    response = client.get(
        "/reports/not-a-real-token/image", headers=auth_headers(dev["token"])
    )

    assert response.status_code == 404


def test_reports_older_than_ninety_days_are_cleared(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Kept long enough to be read, not forever: a free-tier database
    # shouldn't quietly fill with screenshots of bugs fixed months ago.
    from datetime import datetime, timedelta

    from volleyflow.db.models import ProblemReportRow

    dev = _developer(client, monkeypatch)
    alice = identify(client, "Alice")
    db_session.add(
        ProblemReportRow(
            id="ancient",
            message="很久以前",
            reporter="Old",
            created_at=datetime.now() - timedelta(days=91),
        )
    )
    db_session.commit()

    client.post(
        "/reports", json={"message": "新的"}, headers=auth_headers(alice["token"])
    )
    listed = client.get("/reports", headers=auth_headers(dev["token"])).json()

    assert [r["message"] for r in listed] == ["新的"]


def test_identifying_says_whether_you_are_the_developer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # What the profile page reads to decide whether to show the way in to
    # the reports at all.
    dev = identify(client, "Developer")
    monkeypatch.setenv("DEVELOPER_LINE_USER_ID", dev["token"])

    again = client.post(
        "/players/identify",
        json={"id_token": dev["token"], "display_name": "Developer"},
    ).json()
    someone = identify(client, "Someone")

    assert again["is_developer"] is True
    assert someone["is_developer"] is False


def test_signing_up_a_group_charges_each_of_them(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.post(
        f"/games/{game_id}/drop-ins",
        json={
            "people": [
                {"player_name": "Carol", "player_id": carol["id"]},
                {"player_name": "小明", "gender": "male"},
                {"player_name": "小華", "gender": "female"},
            ]
        },
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 200
    results = response.json()["results"]
    assert [r["status"] for r in results] == ["confirmed"] * 3


def test_the_same_name_twice_in_one_signup_is_one_person_signed_up_twice(
    client: TestClient,
) -> None:
    # Within a club a name is one person, so this is the same 小明 twice,
    # and nobody in the group is signed up.
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]

    response = client.post(
        f"/games/{game_id}/drop-ins",
        json={
            "people": [
                {"player_name": "小明", "gender": "male"},
                {"player_name": "小明", "gender": "male"},
            ]
        },
    )

    assert response.status_code == 400
    assert "already signed up" in response.json()["detail"]
    detail = client.get(f"/seasons/{season['id']}").json()
    assert detail["games"][0]["confirmed_drop_ins"] == []


def test_a_group_overflowing_capacity_waitlists_the_last_ones(
    client: TestClient,
) -> None:
    # Capacity is spent in list order, so the caller knows in advance
    # which of their friends misses out.
    season = _start_season(client, member_names=["Alice", "Bob"], capacity=3)
    game_id = season["games"][0]["id"]

    response = client.post(
        f"/games/{game_id}/drop-ins",
        json={
            "people": [
                {"player_name": "第一個", "gender": "male"},
                {"player_name": "第二個", "gender": "male"},
                {"player_name": "第三個", "gender": "female"},
            ]
        },
    )

    assert response.status_code == 200
    assert [r["status"] for r in response.json()["results"]] == [
        "confirmed",
        "waitlisted",
        "waitlisted",
    ]


def test_a_group_naming_a_fixed_member_is_rejected_whole(client: TestClient) -> None:
    # Half-succeeding is the worst state to leave money in, so one bad
    # entry rolls the whole group back.
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    alice_id = client.get(f"/seasons/{season['id']}").json()["members"][0]["id"]

    response = client.post(
        f"/games/{game_id}/drop-ins",
        json={
            "people": [
                {"player_name": "小明", "gender": "male"},
                {"player_name": "Alice", "player_id": alice_id},
            ]
        },
    )

    assert response.status_code == 400
    assert "fixed member" in response.json()["detail"]

    detail = client.get(f"/seasons/{season['id']}").json()
    game = next(g for g in detail["games"] if g["id"] == game_id)
    assert game["confirmed_drop_ins"] == [], "小明 must not have been left signed up"


def test_signing_up_a_new_person_without_a_gender_is_rejected(
    client: TestClient,
) -> None:
    # The roster's 男/女 tags are what the team is picked from.
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]

    response = client.post(
        f"/games/{game_id}/drop-ins",
        json={"people": [{"player_name": "小明"}]},
    )

    assert response.status_code == 422


def test_a_guest_records_who_brought_them_but_you_dont(
    client: TestClient, db_session: Session
) -> None:
    # The fee lands on the guest's own ledger, but the guest has no
    # account and pays nothing — the member who brought them hands over
    # the cash, so the organizer needs to know who that was.
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    results = client.post(
        f"/games/{game_id}/drop-ins",
        json={
            "people": [
                {"player_name": "Carol", "player_id": carol["id"]},
                {"player_name": "小明", "gender": "male"},
            ]
        },
        headers=auth_headers(carol["token"]),
    ).json()["results"]

    brought_by = {
        r["player_id"]: db_session.get(DropInRow, r["id"]).brought_by_player_id
        for r in results
    }

    assert brought_by[carol["id"]] is None, "signing yourself up names nobody"
    guest_id = next(pid for pid in brought_by if pid != carol["id"])
    assert brought_by[guest_id] == carol["id"]


def test_a_cancelled_absence_stops_freeing_up_a_slot(client: TestClient) -> None:
    # expected = members - absences + drop-ins. Counting an absence that
    # was cancelled made the game look emptier than it is, and admitted
    # one drop-in too many for every absence that had ever been undone.
    season = _start_season(client, member_names=["Alice", "Bob"], capacity=2)
    game_id = season["games"][0]["id"]

    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    client.post(f"/absences/{absence['id']}/cancel")

    response = client.post(
        f"/games/{game_id}/drop-ins",
        json={"people": [{"player_name": "小明", "gender": "male"}]},
    )

    assert response.status_code == 200
    assert response.json()["results"][0]["status"] == "waitlisted"


def test_the_money_screen_names_who_brought_each_guest(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    club_id = season["club_id"]
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, club_id, auth_headers(carol["token"]))

    results = client.post(
        f"/games/{game_id}/drop-ins",
        json={
            "people": [
                {"player_name": "Carol", "player_id": carol["id"]},
                {"player_name": "小明", "gender": "male"},
            ]
        },
        headers=auth_headers(carol["token"]),
    ).json()["results"]
    guest_id = next(r["player_id"] for r in results if r["player_id"] != carol["id"])

    balances = client.get(f"/clubs/{club_id}/balances").json()
    by_player = {b["player_id"]: b for b in balances}

    assert by_player[guest_id]["brought_by"] == "Carol"
    assert by_player[carol["id"]]["brought_by"] is None


def test_the_organizer_can_fix_a_typo_in_a_guests_name(client: TestClient) -> None:
    # The guest has no account to correct it from themselves, and the
    # gender on the very same row was always the organizer's to edit.
    season = _start_season(client, member_names=["Alice"], capacity=18)
    game_id = season["games"][0]["id"]
    guest_id = client.post(
        f"/games/{game_id}/drop-ins",
        json={"people": [{"player_name": "小名", "gender": "male"}]},
    ).json()["results"][0]["player_id"]

    response = client.put(f"/players/{guest_id}/name", json={"name": "小明"})

    assert response.status_code == 200
    assert response.json()["name"] == "小明"


def test_an_organizer_still_cannot_rename_someone_with_an_account(
    client: TestClient,
) -> None:
    season = _start_season(client, member_names=["Alice"], capacity=18)
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    # client.headers still carries the organizer's token.
    response = client.put(f"/players/{carol['id']}/name", json={"name": "Renamed"})

    assert response.status_code == 403


def test_someone_can_give_up_their_place_in_the_queue(client: TestClient) -> None:
    # There was no endpoint for this at all: the frontend sent waitlist
    # ids to /drop-ins/{id}/cancel, whose ids are a separate sequence.
    season = _start_season(client, member_names=["A", "B"], capacity=2)
    game_id = season["games"][0]["id"]
    entry_id = client.post(
        f"/games/{game_id}/drop-ins",
        json={"people": [{"player_name": "測試", "gender": "male"}]},
    ).json()["results"][0]["id"]

    response = client.post(f"/waitlist/{entry_id}/cancel")

    assert response.status_code == 200
    detail = client.get(f"/seasons/{season['id']}").json()
    game = next(g for g in detail["games"] if g["id"] == game_id)
    assert game["waitlist_entries"] == []


def test_leaving_the_queue_frees_the_name_to_sign_up_again(client: TestClient) -> None:
    # The state the bug left people in: stuck in the queue, unable to
    # leave, and told "already on the waitlist" when trying again.
    season = _start_season(client, member_names=["A", "B"], capacity=2)
    game_id = season["games"][0]["id"]
    first = client.post(
        f"/games/{game_id}/drop-ins",
        json={"people": [{"player_name": "測試", "gender": "male"}]},
    ).json()["results"][0]

    client.post(f"/waitlist/{first['id']}/cancel")
    again = client.post("/drop-ins", json={"player_name": "測試", "game_id": game_id})

    assert again.status_code == 200


def test_a_waitlist_id_cannot_cancel_someone_elses_drop_in(client: TestClient) -> None:
    # The two tables number independently, so waitlist entry 1 and
    # drop-in 1 are different people. Cancelling by the wrong route must
    # not reach across.
    season = _start_season(client, member_names=["A"], capacity=2)
    game_id = season["games"][0]["id"]
    results = client.post(
        f"/games/{game_id}/drop-ins",
        json={
            "people": [
                {"player_name": "有位子的", "gender": "male"},
                {"player_name": "排隊的", "gender": "male"},
            ]
        },
    ).json()["results"]
    confirmed = next(r for r in results if r["status"] == "confirmed")
    queued = next(r for r in results if r["status"] == "waitlisted")

    client.post(f"/waitlist/{queued['id']}/cancel")

    detail = client.get(f"/seasons/{season['id']}").json()
    game = next(g for g in detail["games"] if g["id"] == game_id)
    assert [d["player_id"] for d in game["confirmed_drop_ins"]] == [
        confirmed["player_id"]
    ], "the confirmed signup must be untouched"


def test_the_club_list_says_your_role_in_each(client: TestClient) -> None:
    # Without this the management pages' club picker offered every club
    # the caller belongs to, putting a management screen in front of an
    # ordinary member of somebody else's club.
    mine = create_club(client, "我開的")
    other = create_club(client, "別人開的")  # resets client to a new organizer
    carol = identify(client, "Carol")
    join_club(client, mine["id"], auth_headers(carol["token"]))
    join_club(client, other["id"], auth_headers(carol["token"]))

    clubs = client.get("/clubs", headers=auth_headers(carol["token"])).json()

    assert {c["name"]: c["role"] for c in clubs} == {
        "我開的": "member",
        "別人開的": "member",
    }


def test_the_organizer_of_a_club_is_told_so(client: TestClient) -> None:
    club = create_club(client, "我開的")
    clubs = client.get("/clubs").json()
    assert [c["role"] for c in clubs if c["id"] == club["id"]] == ["organizer"]


def test_turning_the_air_conditioning_off_refunds_every_member(
    client: TestClient, db_session: Session
) -> None:
    # The whole point of the feature: which nights are cooled is a
    # forecast when the season is booked and a fact on the evening.
    season = _start_season(
        client,
        total_venue_cost="10000",
        game_dates=["2026-08-04", "2026-08-11"],
        member_names=["Alice", "Bob"],
    )
    season_id, game_id = season["id"], season["games"][0]["id"]
    club_id = season["club_id"]
    db_session.execute(
        text("UPDATE seasons SET ac_surcharge = 1000 WHERE id = :s"), {"s": season_id}
    )
    client.put(f"/games/{game_id}/air-conditioning", json={"air_conditioned": True})

    alice = client.get(f"/seasons/{season_id}").json()["members"][0]["id"]
    before = Decimal(
        client.get(f"/clubs/{club_id}/players/{alice}/ledger").json()["balance"]
    )

    client.put(f"/games/{game_id}/air-conditioning", json={"air_conditioned": False})

    after = Decimal(
        client.get(f"/clubs/{club_id}/players/{alice}/ledger").json()["balance"]
    )
    assert after > before, "turning it off must give money back, not take more"


def test_the_air_conditioning_correction_is_an_adjustment_not_an_edit(
    client: TestClient, db_session: Session
) -> None:
    # The billing rules: never edit what someone was already charged.
    season = _start_season(
        client,
        total_venue_cost="10000",
        game_dates=["2026-08-04", "2026-08-11"],
        member_names=["Alice"],
    )
    season_id, game_id = season["id"], season["games"][0]["id"]
    club_id = season["club_id"]
    db_session.execute(
        text("UPDATE seasons SET ac_surcharge = 1000 WHERE id = :s"), {"s": season_id}
    )
    alice = client.get(f"/seasons/{season_id}").json()["members"][0]["id"]
    before = len(
        client.get(f"/clubs/{club_id}/players/{alice}/ledger").json()["entries"]
    )

    client.put(f"/games/{game_id}/air-conditioning", json={"air_conditioned": True})

    entries = client.get(f"/clubs/{club_id}/players/{alice}/ledger").json()["entries"]
    assert len(entries) == before + 1, "a new entry, not a changed one"


def test_setting_the_air_conditioning_to_what_it_already_is_changes_nothing(
    client: TestClient, db_session: Session
) -> None:
    season = _start_season(client, member_names=["Alice"])
    season_id, game_id = season["id"], season["games"][0]["id"]
    club_id = season["club_id"]
    db_session.execute(
        text("UPDATE seasons SET ac_surcharge = 500 WHERE id = :s"), {"s": season_id}
    )
    alice = client.get(f"/seasons/{season_id}").json()["members"][0]["id"]
    before = client.get(f"/clubs/{club_id}/players/{alice}/ledger").json()

    client.put(f"/games/{game_id}/air-conditioning", json={"air_conditioned": False})

    after = client.get(f"/clubs/{club_id}/players/{alice}/ledger").json()
    assert after == before, "a no-op write must not write a zero adjustment"


def test_cancelling_a_drop_in_refunds_what_they_were_actually_charged(
    client: TestClient, db_session: Session
) -> None:
    """Not the share recomputed as of the cancellation.

    The air conditioning setting changes what a game costs, and it can
    change between somebody signing up and cancelling. Refunding a
    freshly recomputed share instead of the amount actually taken left a
    residual balance on somebody no longer connected to the game at all
    — found by a random sweep, not by a real invoice not adding up. See
    routes/_money.py's _record_drop_in_charge and the migration that added
    DropInRow.charged_amount.
    """
    season = _start_season(
        client,
        total_venue_cost="10000",
        game_dates=["2026-08-04"],
        member_names=["Alice"],
        capacity=2,
    )
    season_id, game_id = season["id"], season["games"][0]["id"]
    club_id = season["club_id"]
    db_session.execute(
        text("UPDATE seasons SET ac_surcharge = 1000 WHERE id = :s"), {"s": season_id}
    )
    client.put(f"/games/{game_id}/air-conditioning", json={"air_conditioned": True})

    drop_in = client.post(
        "/drop-ins", json={"player_name": "甲", "game_id": game_id}
    ).json()
    charged = Decimal(
        client.get(f"/clubs/{club_id}/players/{drop_in['player_id']}/ledger").json()[
            "balance"
        ]
    )
    assert charged < 0, "signing up is a charge"

    # The setting is corrected before they cancel — the share this game
    # costs has now moved.
    client.put(f"/games/{game_id}/air-conditioning", json={"air_conditioned": False})
    client.post(f"/drop-ins/{drop_in['id']}/cancel", json={})

    after = Decimal(
        client.get(f"/clubs/{club_id}/players/{drop_in['player_id']}/ledger").json()[
            "balance"
        ]
    )
    assert after == 0, (
        f"charged then cancelled must net to zero, not {after} — "
        "the refund used today's share instead of what was actually charged"
    )


def test_a_member_cannot_change_the_air_conditioning(client: TestClient) -> None:
    season = _start_season(client, member_names=["Alice"])
    game_id = season["games"][0]["id"]
    carol = identify(client, "Carol")
    join_club(client, season["club_id"], auth_headers(carol["token"]))

    response = client.put(
        f"/games/{game_id}/air-conditioning",
        json={"air_conditioned": True},
        headers=auth_headers(carol["token"]),
    )

    assert response.status_code == 403


def test_the_air_conditioning_cannot_be_changed_after_settling(
    client: TestClient, db_session: Session
) -> None:
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice"]
    )
    season_id, game_id = season["id"], season["games"][0]["id"]
    db_session.execute(
        text("UPDATE seasons SET ac_surcharge = 500 WHERE id = :s"), {"s": season_id}
    )
    client.post(f"/seasons/{season_id}/settle")

    response = client.put(
        f"/games/{game_id}/air-conditioning", json={"air_conditioned": True}
    )

    assert response.status_code == 400


def test_a_season_can_be_created_with_cooled_nights(client: TestClient) -> None:
    # The organizer's forecast, entered once when the season is booked.
    club = create_club(client)
    response = client.post(
        f"/clubs/{club['id']}/seasons",
        json={
            "total_venue_cost": "45900",
            "ac_surcharge": "450",
            "game_dates": [f"2026-10-{d:02d}" for d in (6, 13, 20, 27)],
            "air_conditioned_dates": ["2026-10-06", "2026-10-13"],
            "member_names": [f"Member {i}" for i in range(18)],
        },
    )

    assert response.status_code == 200
    detail = client.get(f"/seasons/{response.json()['id']}").json()
    cooled = {g["date"] for g in detail["games"] if g["air_conditioned"]}
    assert cooled == {"2026-10-06", "2026-10-13"}


def test_a_cooled_game_is_priced_higher_than_a_plain_one(client: TestClient) -> None:
    # A season that divides exactly, end to end through the API: 12
    # games, 6 cooled, 45900 transferred, 450 a night for the air
    # conditioning.
    club = create_club(client)
    dates = [f"2026-10-{d:02d}" for d in range(1, 13)]
    season = client.post(
        f"/clubs/{club['id']}/seasons",
        json={
            "total_venue_cost": "45900",
            "ac_surcharge": "450",
            "game_dates": dates,
            "air_conditioned_dates": dates[:6],
            "member_names": [f"Member {i}" for i in range(18)],
        },
    ).json()

    games = client.get(f"/seasons/{season['id']}").json()["games"]
    cooled = [Decimal(g["share"]) for g in games if g["air_conditioned"]]
    plain = [Decimal(g["share"]) for g in games if not g["air_conditioned"]]

    assert cooled == [Decimal("225")] * 6
    assert plain == [Decimal("200")] * 6
    assert sum(cooled + plain) * 18 == Decimal("45900")


def test_a_drop_in_on_a_cooled_night_pays_the_cooled_price(
    client: TestClient,
) -> None:
    club = create_club(client)
    season = client.post(
        f"/clubs/{club['id']}/seasons",
        json={
            "total_venue_cost": "10000",
            "ac_surcharge": "1000",
            "game_dates": ["2026-10-06", "2026-10-13"],
            "air_conditioned_dates": ["2026-10-06"],
            # Four members against a capacity of five, so the guest below
            # has a slot to take. Prices divide by the five.
            "member_names": ["Alice", "Bob", "Carol", "Dave"],
            "capacity": 5,
        },
    ).json()
    cooled, plain = season["games"]

    results = []
    for game in (cooled, plain):
        guest = client.post(
            f"/games/{game['id']}/drop-ins",
            json={"people": [{"player_name": f"Guest {game['id']}", "gender": "male"}]},
        ).json()["results"][0]
        ledger = client.get(
            f"/clubs/{club['id']}/players/{guest['player_id']}/ledger"
        ).json()
        results.append(-Decimal(ledger["balance"]))

    assert results == [Decimal("1100"), Decimal("900")]


def _priced_season_with_a_drop_in(client: TestClient) -> tuple[dict[str, Any], int]:
    """Two games, the first forecast cooled; Dan signs up for it."""
    season = _start_season(
        client,
        total_venue_cost="20000",
        member_names=["Alice", "Bob"],
        capacity=4,
        game_dates=["2031-08-19", "2031-08-26"],
    )
    client.patch(f"/seasons/{season['id']}", json={"ac_surcharge": "1000"})
    client.put(
        f"/seasons/{season['id']}/air-conditioned-dates", json={"dates": ["2031-08-19"]}
    )
    dan = client.post(
        "/drop-ins",
        json={
            "player_name": "Dan",
            "game_id": season["games"][0]["id"],
            "gender": "male",
        },
    ).json()
    return season, dan["player_id"]


def _night_price_and_owed(
    client: TestClient, season: dict[str, Any], player_id: int
) -> tuple[Decimal, Decimal]:
    game_id = season["games"][0]["id"]
    games = client.get(f"/seasons/{season['id']}").json()["games"]
    share = next(Decimal(g["share"]) for g in games if g["id"] == game_id)
    ledger = client.get(f"/clubs/{season['club_id']}/players/{player_id}/ledger").json()
    return share, -Decimal(ledger["balance"])


@pytest.mark.parametrize(
    ("change", "method", "path", "body"),
    [
        (
            "the AC did not run",
            "put",
            "/games/{game}/air-conditioning",
            {"air_conditioned": False},
        ),
        (
            "the forecast was corrected",
            "put",
            "/seasons/{season}/air-conditioned-dates",
            {"dates": []},
        ),
        ("the capacity was raised", "patch", "/seasons/{season}", {"capacity": 6}),
        (
            "the venue cost changed",
            "patch",
            "/seasons/{season}",
            {"total_venue_cost": "16000"},
        ),
        ("the surcharge rose", "patch", "/seasons/{season}", {"ac_surcharge": "2000"}),
        (
            "the night moved venue",
            "patch",
            "/games/{game}",
            {"venue_cost_delta": "800"},
        ),
    ],
)
def test_a_drop_in_pays_the_nights_price_after_it_changes(
    client: TestClient, change: str, method: str, path: str, body: dict[str, Any]
) -> None:
    season, dan = _priced_season_with_a_drop_in(client)
    price_at_signup, _ = _night_price_and_owed(client, season, dan)
    url = path.format(season=season["id"], game=season["games"][0]["id"])

    response = getattr(client, method)(url, json=body)

    assert response.status_code in (200, 204), response.text
    price, owed = _night_price_and_owed(client, season, dan)
    assert price != price_at_signup, f"{change} should re-price the night"
    assert owed == price, change


def test_a_covered_absence_refunds_what_the_drop_in_paid_after_a_price_rise(
    client: TestClient,
) -> None:
    # The books: what the club hands Alice back for her night is what it
    # took from Dan for the same night, so a later price rise cannot
    # leave the club paying out more than it collected.
    season, dan = _priced_season_with_a_drop_in(client)
    client.post(
        "/absences",
        json={"player_name": "Alice", "game_id": season["games"][0]["id"]},
    )

    client.patch(f"/seasons/{season['id']}", json={"ac_surcharge": "2000"})

    _, dan_paid = _night_price_and_owed(client, season, dan)
    settlement = client.get(f"/seasons/{season['id']}/settlement").json()
    alice = next(m for m in settlement["members"] if m["player_name"] == "Alice")
    assert Decimal(alice["refund"]) == dan_paid


def test_cancelling_a_drop_in_after_a_price_change_leaves_nothing_owed(
    client: TestClient,
) -> None:
    season, dan = _priced_season_with_a_drop_in(client)
    client.put(
        f"/games/{season['games'][0]['id']}/air-conditioning",
        json={"air_conditioned": False},
    )
    drop_in = next(
        d
        for d in client.get(f"/seasons/{season['id']}").json()["games"][0][
            "confirmed_drop_ins"
        ]
        if d["player_name"] == "Dan"
    )

    client.post(f"/drop-ins/{drop_in['id']}/cancel")

    _, owed = _night_price_and_owed(client, season, dan)
    assert owed == 0, "the refund is what was charged after the adjustment"


def test_changing_the_air_conditioning_price_is_blocked_after_settling(
    client: TestClient,
) -> None:
    # A game's price is the venue cost minus the surcharge, so moving
    # either would re-price a season whose ledger is already closed.
    season = _start_season(
        client, game_dates=["2026-08-18", "2026-08-25"], member_names=["Alice"]
    )
    client.post(f"/seasons/{season['id']}/settle")

    response = client.patch(f"/seasons/{season['id']}", json={"ac_surcharge": "500"})

    assert response.status_code == 400


def test_a_season_s_games_always_come_back_in_calendar_order(
    client: TestClient, db_session: Session
) -> None:
    # Without ORDER BY, Postgres returns rows in whatever order the heap
    # gives it — and an UPDATE rewrites a row, moving it. Toggling one
    # game's air conditioning was enough to put 9/22 ahead of 9/15, and
    # the card that shows "the next game" takes the first future one in
    # the list. The game was never missing; the order was.
    club = create_club(client)
    dates = ["2026-11-03", "2026-11-10", "2026-11-17", "2026-11-24"]
    season = client.post(
        f"/clubs/{club['id']}/seasons",
        json={
            "total_venue_cost": "10000",
            "game_dates": dates,
            "member_names": ["Alice", "Bob"],
        },
    ).json()

    # Rewrite the middle rows, the way any edit to them would.
    for game in client.get(f"/seasons/{season['id']}").json()["games"][1:3]:
        db_session.execute(
            text(
                "UPDATE games SET air_conditioned = NOT air_conditioned WHERE id = :g"
            ),
            {"g": game["id"]},
        )
    db_session.commit()

    got = [g["date"] for g in client.get(f"/seasons/{season['id']}").json()["games"]]

    assert got == dates


def test_a_date_added_later_still_sorts_by_when_it_is(client: TestClient) -> None:
    # id order and calendar order diverge the moment a one-off date is
    # added to an existing season.
    season = _start_season(
        client, game_dates=["2026-12-01", "2026-12-15"], member_names=["Alice"]
    )
    club_id = season["club_id"]
    later = client.post(
        f"/clubs/{club_id}/seasons",
        json={
            "total_venue_cost": "1000",
            "game_dates": ["2026-12-08", "2026-12-01"],
            "member_names": ["Alice"],
        },
    ).json()

    got = [g["date"] for g in client.get(f"/seasons/{later['id']}").json()["games"]]

    assert got == ["2026-12-01", "2026-12-08"]


def test_no_route_can_swallow_a_later_one() -> None:
    # FastAPI matches in registration order, so an earlier `/seasons/{id}`
    # would answer a later `/seasons/current`. Expanding each parameter to
    # one path segment and matching it against every later route with a
    # method in common finds any such pair.
    def walk(routes: list[Any]) -> list[APIRoute]:
        found: list[APIRoute] = []
        for route in routes:
            if isinstance(route, APIRoute):
                found.append(route)
            elif hasattr(route, "original_router"):
                found.extend(walk(route.original_router.routes))
        return found

    routes = walk(app.routes)
    shadowed = [
        (a.path, b.path)
        for i, a in enumerate(routes)
        for b in routes[i + 1 :]
        if a.methods & b.methods
        and a.path != b.path
        and re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", a.path), b.path)
    ]

    assert len(routes) > 50
    assert shadowed == []

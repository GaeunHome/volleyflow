"""What may still move once a game has started, or has been called off.

A place that opens is offered to the queue only while somebody could still
turn up and play. Correcting the record afterwards (a no-show, a roster
edit) must not put anybody on a court they never stood on, or charge them
for it. A called-off game keeps the roster it had.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.factories import start_season
from volleyflow.api.routes import _attendance

NIGHT = date(2031, 8, 19)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Sets the wall clock the attendance rules read."""

    def set_to(moment: datetime) -> None:
        monkeypatch.setattr(_attendance, "_now_in_taiwan", lambda: moment)

    return set_to


def _full_game(client: TestClient, **overrides: Any) -> tuple[dict[str, Any], int]:
    """Alice, Bob and a drop-in fill three places; Quinn waits."""
    season = start_season(
        client,
        total_venue_cost="600",
        member_names=["Alice", "Bob"],
        capacity=3,
        game_dates=[NIGHT.isoformat(), (NIGHT + timedelta(days=7)).isoformat()],
        game_start_time="20:00",
        **overrides,
    )
    game_id: int = season["games"][0]["id"]
    for name in ["Dave", "Quinn"]:
        client.post("/drop-ins", json={"player_name": name, "game_id": game_id})
    return season, game_id


def _game(client: TestClient, season: dict[str, Any], game_id: int) -> dict[str, Any]:
    games = client.get(f"/seasons/{season['id']}").json()["games"]
    found: dict[str, Any] = next(g for g in games if g["id"] == game_id)
    return found


def _names(rows: list[dict[str, Any]]) -> list[str]:
    return [row["player_name"] for row in rows]


def _balance(client: TestClient, season: dict[str, Any], name: str) -> Decimal:
    members = client.get(f"/clubs/{season['club_id']}/members").json()
    player_id = next(m["id"] for m in members if m["name"] == name)
    ledger = client.get(f"/clubs/{season['club_id']}/players/{player_id}/ledger").json()
    return Decimal(ledger["balance"])


BEFORE = datetime(2031, 8, 19, 19, 59)
STARTED = datetime(2031, 8, 19, 20, 0)
NEXT_DAY = datetime(2031, 8, 20, 9, 0)


@pytest.mark.parametrize("moment", [STARTED, NEXT_DAY])
def test_a_no_show_recorded_after_the_start_leaves_the_queue_alone(
    client: TestClient, clock: Any, moment: datetime
) -> None:
    season, game_id = _full_game(client)
    clock(moment)

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )

    assert response.json()["promoted_from_waitlist"] is None
    game = _game(client, season, game_id)
    assert _names(game["confirmed_drop_ins"]) == ["Dave"]
    assert _names(game["waitlist_entries"]) == ["Quinn"]
    assert _balance(client, season, "Quinn") == 0


@pytest.mark.parametrize("moment", [STARTED, NEXT_DAY])
def test_a_drop_in_removed_after_the_start_is_not_replaced_from_the_queue(
    client: TestClient, clock: Any, moment: datetime
) -> None:
    season, game_id = _full_game(client)
    dave = _game(client, season, game_id)["confirmed_drop_ins"][0]
    clock(moment)

    response = client.post(f"/drop-ins/{dave['id']}/cancel")

    assert response.json()["promoted_from_waitlist"] is None
    game = _game(client, season, game_id)
    assert game["confirmed_drop_ins"] == []
    assert _balance(client, season, "Dave") == 0
    assert _balance(client, season, "Quinn") == 0


def test_a_place_opened_just_before_the_start_still_goes_to_the_queue(
    client: TestClient, clock: Any
) -> None:
    season, game_id = _full_game(client)
    clock(BEFORE)

    client.post("/absences", json={"player_name": "Alice", "game_id": game_id})

    game = _game(client, season, game_id)
    assert _names(game["confirmed_drop_ins"]) == ["Dave", "Quinn"]


def test_a_game_with_no_start_time_offers_places_all_that_day(
    client: TestClient, clock: Any
) -> None:
    season = start_season(
        client, member_names=["Alice"], capacity=1, game_dates=[NIGHT.isoformat()]
    )
    game_id = season["games"][0]["id"]
    client.post("/drop-ins", json={"player_name": "Quinn", "game_id": game_id})
    clock(datetime(2031, 8, 19, 23, 59))

    response = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    )

    assert response.json()["promoted_from_waitlist"] is not None


def test_leaving_the_roster_after_the_start_promotes_only_into_later_games(
    client: TestClient, clock: Any
) -> None:
    season, tonight = _full_game(client)
    later = season["games"][1]["id"]
    for name in ["Dave", "Quinn"]:
        client.post("/drop-ins", json={"player_name": name, "game_id": later})
    clock(STARTED)

    client.delete(f"/seasons/{season['id']}/members/{season['member_ids'][0]}")

    assert _names(_game(client, season, tonight)["waitlist_entries"]) == ["Quinn"]
    assert _names(_game(client, season, later)["waitlist_entries"]) == []


def test_raising_capacity_after_the_start_promotes_only_into_later_games(
    client: TestClient, clock: Any
) -> None:
    season, tonight = _full_game(client)
    later = season["games"][1]["id"]
    for name in ["Dave", "Quinn"]:
        client.post("/drop-ins", json={"player_name": name, "game_id": later})
    clock(STARTED)

    client.patch(f"/seasons/{season['id']}", json={"capacity": 4})

    assert _names(_game(client, season, tonight)["waitlist_entries"]) == ["Quinn"]
    assert _names(_game(client, season, later)["waitlist_entries"]) == []


def test_joining_the_roster_after_the_start_displaces_nobody_who_played(
    client: TestClient, clock: Any
) -> None:
    season, tonight = _full_game(client)
    clock(STARTED)

    added = client.post(f"/seasons/{season['id']}/members", json={"player_name": "Eve"})

    assert added.json()["displaced_drop_ins"] == []
    game = _game(client, season, tonight)
    assert _names(game["confirmed_drop_ins"]) == ["Dave"]
    assert "Eve" in _names(game["absences"])


def test_a_called_off_game_takes_no_attendance_change(client: TestClient) -> None:
    season, game_id = _full_game(client)
    absence = client.post(
        "/absences", json={"player_name": "Alice", "game_id": game_id}
    ).json()
    client.post("/drop-ins", json={"player_name": "Rae", "game_id": game_id})
    before = _game(client, season, game_id)
    dave = before["confirmed_drop_ins"][0]
    rae = before["waitlist_entries"][0]
    client.post(f"/games/{game_id}/cancel", json={"refunded": False})

    responses = [
        client.post("/absences", json={"player_name": "Bob", "game_id": game_id}),
        client.post(f"/absences/{absence['id']}/cancel"),
        client.put(
            f"/absences/{absence['id']}/substitute", json={"player_name": "Sam"}
        ),
        client.post("/drop-ins", json={"player_name": "Sam", "game_id": game_id}),
        client.post(
            f"/games/{game_id}/drop-ins",
            json={"people": [{"player_name": "Sam", "gender": "male"}]},
        ),
        client.post(f"/drop-ins/{dave['id']}/cancel"),
        client.post(f"/waitlist/{rae['id']}/cancel"),
        client.post(
            f"/waitlist/{rae['id']}/promote", json={"replacing_drop_in_id": dave["id"]}
        ),
    ]

    assert [r.status_code for r in responses] == [400] * len(responses)
    assert {r.json()["detail"] for r in responses} == {
        "This game is cancelled, so its roster cannot change"
    }
    after = _game(client, season, game_id)
    for listed in ["absences", "confirmed_drop_ins", "waitlist_entries"]:
        assert _names(after[listed]) == _names(before[listed])


def test_a_refunded_cancellation_gives_drop_ins_their_fee_back(
    client: TestClient,
) -> None:
    season, game_id = _full_game(client)
    assert _balance(client, season, "Dave") == -100

    client.post(f"/games/{game_id}/cancel", json={"refunded": True})

    assert _balance(client, season, "Dave") == 0
    row = next(
        r
        for r in client.get(
            f"/clubs/{season['club_id']}/balances?season_id={season['id']}"
        ).json()
        if r["nights"]
    )
    assert [n["charged"] for n in row["nights"]] == ["0"]


def test_a_drop_in_who_paid_for_a_refunded_night_is_owed_it_back(
    client: TestClient,
) -> None:
    season, game_id = _full_game(client)
    members = client.get(f"/clubs/{season['club_id']}/members").json()
    dave = next(m["id"] for m in members if m["name"] == "Dave")
    paid = client.post(
        f"/clubs/{season['club_id']}/players/{dave}/payments",
        json={"amount": "100", "season_id": season["id"], "game_id": game_id},
    )
    assert paid.status_code == 200, paid.text

    client.post(f"/games/{game_id}/cancel", json={"refunded": True})

    assert _balance(client, season, "Dave") == 100


def test_an_unrefunded_cancellation_keeps_charge_and_refund_equal_when_repriced(
    client: TestClient,
) -> None:
    # Alice's place is Dave's, so whatever she is refunded is what he pays,
    # also after the night has been called off and the season costs more.
    season = start_season(
        client,
        total_venue_cost="400",
        member_names=["Alice", "Bob"],
        capacity=2,
        game_dates=[NIGHT.isoformat(), (NIGHT + timedelta(days=7)).isoformat()],
    )
    game_id = season["games"][0]["id"]
    client.post("/absences", json={"player_name": "Alice", "game_id": game_id})
    client.post("/drop-ins", json={"player_name": "Dave", "game_id": game_id})
    client.post(f"/games/{game_id}/cancel", json={"refunded": False})

    client.patch(f"/seasons/{season['id']}", json={"total_venue_cost": "600"})

    settlement = client.get(f"/seasons/{season['id']}/settlement").json()
    alice = next(m for m in settlement["members"] if m["player_name"] == "Alice")
    assert Decimal(alice["refund"]) == 150
    assert _balance(client, season, "Dave") == -150


def test_leaving_the_roster_does_not_charge_for_a_night_that_was_refunded(
    client: TestClient,
) -> None:
    # Dave's signup is set aside while he is a fixed member and comes back
    # when he leaves, but that night has been refunded in the meantime.
    season, game_id = _full_game(client)
    added = client.post(
        f"/seasons/{season['id']}/members", json={"player_name": "Dave"}
    ).json()
    client.post(f"/games/{game_id}/cancel", json={"refunded": True})

    client.delete(f"/seasons/{season['id']}/members/{added['id']}")

    assert _balance(client, season, "Dave") == 0

"""Adding somebody to the fixed roster and taking them off again.

A member added to the season roster and removed again keeps every
drop-in night they actually played, and the fee that goes with it.
"""

from typing import Any

from fastapi.testclient import TestClient

from tests.api.factories import start_season


def _ledger_total(client: TestClient, season: dict[str, Any], player_id: int) -> float:
    body = client.get(f"/clubs/{season['club_id']}/players/{player_id}/ledger").json()
    return float(body["balance"])


def test_a_drop_in_survives_being_made_a_member_and_unmade(
    client: TestClient,
) -> None:
    season = start_season(client, member_names=["Alice"], capacity=18)
    game = season["games"][0]
    carol = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game["id"]}
    ).json()
    assert carol["status"] == "confirmed"
    owed_as_drop_in = _ledger_total(client, season, carol["player_id"])
    assert owed_as_drop_in != 0, "she played one game and was charged for it"

    client.post(f"/seasons/{season['id']}/members", json={"player_name": "Carol"})
    client.delete(f"/seasons/{season['id']}/members/{carol['player_id']}")

    playing = client.get(f"/seasons/{season['id']}").json()["games"][0][
        "confirmed_drop_ins"
    ]
    assert [p["player_name"] for p in playing] == ["Carol"], (
        "she was on court that night; taking her off the roster cannot "
        "erase that she played"
    )
    assert _ledger_total(client, season, carol["player_id"]) == owed_as_drop_in, (
        "and she still owes for the game she played"
    )


def test_a_signup_the_player_cancelled_themselves_stays_cancelled(
    client: TestClient,
) -> None:
    # The other half of the same fix. Both kinds of cancellation look
    # identical in cancelled_at, and putting this one back would drop
    # somebody onto a roster they had deliberately left.
    season = start_season(client, member_names=["Alice"], capacity=18)
    game = season["games"][0]
    carol = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game["id"]}
    ).json()
    client.post(f"/drop-ins/{carol['id']}/cancel")

    client.post(f"/seasons/{season['id']}/members", json={"player_name": "Carol"})
    client.delete(f"/seasons/{season['id']}/members/{carol['player_id']}")

    playing = client.get(f"/seasons/{season['id']}").json()["games"][0][
        "confirmed_drop_ins"
    ]
    assert playing == []
    assert _ledger_total(client, season, carol["player_id"]) == 0, (
        "she cancelled, so she owes nothing"
    )


def test_a_member_is_not_billed_twice_for_a_night_they_signed_up_for(
    client: TestClient,
) -> None:
    # What the absorption is for in the first place — guarded here so
    # the restore can't be "fixed" by simply not absorbing.
    season = start_season(
        client, member_names=["Alice"], capacity=18, total_venue_cost="1000"
    )
    game = season["games"][0]
    carol = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game["id"]}
    ).json()

    client.post(f"/seasons/{season['id']}/members", json={"player_name": "Carol"})

    entries = client.get(
        f"/clubs/{season['club_id']}/players/{carol['player_id']}/ledger"
    ).json()["entries"]
    drop_in_total = sum(
        float(e["amount"]) for e in entries if e["entry_type"] == "drop_in_fee_charged"
    )
    assert drop_in_total == 0, "the drop-in fee was handed back in full"
    playing = client.get(f"/seasons/{season['id']}").json()["games"][0][
        "confirmed_drop_ins"
    ]
    assert playing == [], "she attends as a member now, not as a drop-in"


def test_a_signup_an_absence_left_cancelled_is_never_restored_later(
    client: TestClient,
) -> None:
    # Regression: removing a member answered 500. A game the member took
    # leave from is skipped by the restore — the absence is the later
    # word on that night — but the marker stayed on the row, so the next
    # round trip marked a second row for the same game and the restore
    # put both of them back: the same person twice on one slot.
    season = start_season(client, member_names=["Alice"], capacity=18)
    game = season["games"][0]
    carol = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game["id"]}
    ).json()
    client.post(f"/seasons/{season['id']}/members", json={"player_name": "Carol"})
    client.post("/absences", json={"player_name": "Carol", "game_id": game["id"]})
    client.delete(f"/seasons/{season['id']}/members/{carol['player_id']}")
    client.post("/drop-ins", json={"player_name": "Carol", "game_id": game["id"]})
    client.post(f"/seasons/{season['id']}/members", json={"player_name": "Carol"})

    removed = client.delete(f"/seasons/{season['id']}/members/{carol['player_id']}")

    assert removed.status_code == 204, removed.text
    playing = client.get(f"/seasons/{season['id']}").json()["games"][0][
        "confirmed_drop_ins"
    ]
    assert [p["player_name"] for p in playing] == ["Carol"], (
        "she signed up for that night once, so she stands in one slot"
    )


def test_going_on_and_off_the_roster_twice_lands_in_the_same_place(
    client: TestClient,
) -> None:
    # Absorption sets the marker and the restore clears it, so a second
    # round trip has to behave exactly like the first rather than
    # doubling anything up.
    season = start_season(client, member_names=["Alice"], capacity=18)
    game = season["games"][0]
    carol = client.post(
        "/drop-ins", json={"player_name": "Carol", "game_id": game["id"]}
    ).json()
    owed = _ledger_total(client, season, carol["player_id"])

    for _ in range(2):
        client.post(f"/seasons/{season['id']}/members", json={"player_name": "Carol"})
        client.delete(f"/seasons/{season['id']}/members/{carol['player_id']}")

    assert _ledger_total(client, season, carol["player_id"]) == owed
    playing = client.get(f"/seasons/{season['id']}").json()["games"][0][
        "confirmed_drop_ins"
    ]
    assert [p["player_name"] for p in playing] == ["Carol"]


def test_a_substitute_back_from_the_roster_no_longer_stands_in_for_a_returned_member(
    client: TestClient,
) -> None:
    # Sam stands in for Alice, becomes a fixed member, Alice takes her leave
    # back, and Sam leaves the roster again. Sam's signup returns, but there
    # is no absence left for it to cover: a link to the withdrawn one would
    # hide Sam from the count of who fills Bob's place.
    season = start_season(
        client, member_names=["Alice", "Bob"], capacity=3, game_dates=["2031-08-19"]
    )
    game_id = season["games"][0]["id"]
    leave = client.post(
        "/absences",
        json={
            "player_name": "Alice",
            "game_id": game_id,
            "substitute": {"player_name": "Sam"},
        },
    ).json()
    members = f"/seasons/{season['id']}/members"
    sam = client.post(members, json={"player_name": "Sam"}).json()
    client.post(f"/absences/{leave['id']}/cancel")
    client.delete(f"{members}/{sam['id']}")

    bobs = client.post(
        "/absences", json={"player_name": "Bob", "game_id": game_id}
    ).json()

    game = client.get(f"/seasons/{season['id']}").json()["games"][0]
    assert [a["filled_by"] for a in game["absences"]] == ["Sam"]
    client.post(members, json={"player_name": "Rae"})
    client.post(f"/absences/{bobs['id']}/cancel")
    game = client.get(f"/seasons/{season['id']}").json()["games"][0]
    assert game["confirmed_drop_ins"] == []


def test_a_substitute_back_from_the_roster_does_not_double_up_on_an_absence(
    client: TestClient,
) -> None:
    # While Sam was a fixed member, Alice named somebody else. Only one
    # person can be her 代打, so Sam comes back as an ordinary drop-in and
    # covers whoever else is away.
    season = start_season(
        client, member_names=["Alice", "Bob"], capacity=4, game_dates=["2031-08-19"]
    )
    game_id = season["games"][0]["id"]
    leave = client.post(
        "/absences",
        json={
            "player_name": "Alice",
            "game_id": game_id,
            "substitute": {"player_name": "Sam"},
        },
    ).json()
    members = f"/seasons/{season['id']}/members"
    sam = client.post(members, json={"player_name": "Sam"}).json()
    client.put(f"/absences/{leave['id']}/substitute", json={"player_name": "Tess"})
    client.delete(f"{members}/{sam['id']}")

    client.post("/absences", json={"player_name": "Bob", "game_id": game_id})

    game = client.get(f"/seasons/{season['id']}").json()["games"][0]
    filled = {a["player_name"]: a["filled_by"] for a in game["absences"]}
    assert filled == {"Alice": "Tess", "Bob": "Sam"}


def test_a_substitute_back_from_the_roster_stands_in_again_while_still_needed(
    client: TestClient,
) -> None:
    season = start_season(
        client, member_names=["Alice", "Bob"], capacity=3, game_dates=["2031-08-19"]
    )
    client.post(
        "/absences",
        json={
            "player_name": "Alice",
            "game_id": season["games"][0]["id"],
            "substitute": {"player_name": "Sam"},
        },
    )
    members = f"/seasons/{season['id']}/members"
    sam = client.post(members, json={"player_name": "Sam"}).json()

    client.delete(f"{members}/{sam['id']}")

    game = client.get(f"/seasons/{season['id']}").json()["games"][0]
    assert [a["covered_by"] for a in game["absences"]] == ["Sam"]

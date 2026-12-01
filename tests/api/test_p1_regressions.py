"""Club boundaries and whole-dollar amounts at the API boundary."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.api.factories import (
    auth_headers,
    create_club,
    identify,
    join_club,
    start_season,
)
from volleyflow.api.routes._people import _now, _today_in_taiwan
from volleyflow.db.models import ClubMemberRow, DropInRow, LedgerEntryRow, PlayerRow


@pytest.mark.parametrize("elsewhere", ["source", "target", "guest"])
def test_link_with_another_clubs_relationship_is_refused(
    client: TestClient, db_session: Session, elsewhere: str
) -> None:
    local = create_club(client, "Quartz")
    source = identify(client, "Veylo")
    join_club(client, local["id"], auth_headers(source["token"]))
    target = client.post(f"/clubs/{local['id']}/guests", json={"name": "Nimvo"}).json()
    foreign = create_club(client, "Cairn")
    if elsewhere == "target":
        db_session.add(
            ClubMemberRow(
                club_id=foreign["id"],
                player_id=target["id"],
                role="member",
                joined_at=_now(),
            )
        )
        db_session.commit()
    else:
        join_club(client, foreign["id"], auth_headers(source["token"]))
    signup_id = None
    if elsewhere == "guest":
        season = start_season(client, club_id=foreign["id"])
        signup = client.post(
            "/drop-ins",
            headers=auth_headers(source["token"]),
            json={"player_name": "Fenvik", "game_id": season["games"][0]["id"]},
        )
        assert signup.status_code == 200
        signup_id = signup.json()["id"]
        membership = db_session.get(ClubMemberRow, (foreign["id"], source["id"]))
        assert membership is not None
        db_session.delete(membership)
        db_session.commit()

    response = client.post(
        f"/clubs/{local['id']}/players/{target['id']}/link",
        headers=auth_headers(local["organizer_token"]),
        json={"line_player_id": source["id"]},
    )

    assert response.status_code == 400, response.text
    source_row = db_session.get(PlayerRow, source["id"])
    assert source_row is not None
    assert source_row.line_user_id == source["token"]
    if signup_id is not None:
        guest = db_session.get(DropInRow, signup_id)
        assert guest is not None
        assert guest.brought_by_player_id == source["id"]
    else:
        player_id = source["id"] if elsewhere == "source" else target["id"]
        assert db_session.get(ClubMemberRow, (foreign["id"], player_id)) is not None


@pytest.mark.parametrize("scope", ["other_club", "other_player", "changed_payment"])
def test_payment_token_collision_is_refused(
    client: TestClient, db_session: Session, scope: str
) -> None:
    local = create_club(client, "Quartz")
    url = f"/clubs/{local['id']}/players/{local['organizer_id']}/payments"
    payload = {"amount": "315", "client_token": "quartz-cash", "note": "Quartz"}
    booked = client.post(url, json=payload)
    assert booked.status_code == 200
    replay = client.post(url, json={**payload, "amount": "315.00"})
    assert replay.json() == booked.json()
    if scope == "other_club":
        foreign = create_club(client, "Cairn")
        url = f"/clubs/{foreign['id']}/players/{foreign['organizer_id']}/payments"
    elif scope == "other_player":
        guest = client.post(
            f"/clubs/{local['id']}/guests", json={"name": "Nimvo"}
        ).json()
        url = f"/clubs/{local['id']}/players/{guest['id']}/payments"
    else:
        payload = {**payload, "amount": "316"}

    response = client.post(url, json=payload)

    assert response.status_code == 409, response.text
    assert db_session.query(LedgerEntryRow).count() == 1


@pytest.mark.parametrize("with_game", [False, True])
def test_payment_with_a_season_outside_its_scope_is_refused(
    client: TestClient, with_game: bool
) -> None:
    other = start_season(client)
    local = start_season(client)
    signup = client.post(
        "/drop-ins",
        json={"game_id": local["games"][0]["id"], "player_name": "Nimvo"},
    )
    assert signup.status_code == 200
    url = f"/clubs/{local['club_id']}/players/{signup.json()['player_id']}/payments"
    payload = {"amount": "125", "season_id": other["id"]}
    if with_game:
        payload["game_id"] = local["games"][0]["id"]

    response = client.post(url, json=payload)

    assert response.status_code == (400 if with_game else 404), response.text


@pytest.mark.parametrize("amount", ["12.5", "10000000000", "-10000000000"])
@pytest.mark.parametrize("at_settlement", [False, True])
def test_cash_outside_whole_dollar_storage_bounds_is_refused(
    client: TestClient, amount: str, at_settlement: bool
) -> None:
    club = create_club(client)
    yesterday = _today_in_taiwan() - timedelta(days=1)
    season = start_season(client, club_id=club["id"], game_dates=[str(yesterday)])
    player = season["member_ids"][0]
    if at_settlement:
        url = f"/seasons/{season['id']}/settle"
        payload = {"cash": [{"player_id": player, "amount": amount}]}
    else:
        url = f"/clubs/{club['id']}/players/{player}/payments"
        payload = {"amount": amount}

    response = client.post(url, json=payload)

    assert response.status_code == 422, response.text


def test_venue_delta_that_makes_one_game_cost_negative_is_refused(
    client: TestClient,
) -> None:
    season = start_season(client, total_venue_cost="100")
    url = f"/games/{season['games'][0]['id']}"

    response = client.patch(url, json={"venue_cost_delta": "-51"})

    assert response.status_code == 400, response.text
    details = client.get(f"/seasons/{season['id']}").json()
    assert details["total_venue_cost"] == "100"
    assert details["games"][0]["venue_cost_delta"] == "0"

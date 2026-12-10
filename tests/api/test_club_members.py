import pytest
from sqlalchemy import delete

from tests.api.factories import (
    assert_games_locked_before_writes,
    auth_headers,
    capture_postgres_sql,
    identify,
    join_club,
)
from tests.api.test_p1_concurrency import Court
from tests.api.test_p1_concurrency import court as _court
from volleyflow.db.engine import get_session
from volleyflow.db.models import DropInRow, PlayerRow

court = _court


@pytest.mark.postgres
def test_linking_account_locks_affected_games_before_reassigning_guest_signups(
    court: Court,
) -> None:
    season = court.season(two_games=True)
    target_id = season["member_ids"][0]
    source = identify(court.client, "Link source")
    headers = auth_headers(source["token"])
    assert join_club(court.client, court.club_id, headers).status_code == 200
    signup_ids: list[int] = []
    for game in reversed(season["games"]):
        signup = court.client.post(
            "/drop-ins",
            json={"game_id": game["id"], "player_name": "Link guest"},
            headers=headers,
        )
        assert signup.status_code == 200, signup.text
        assert signup.json()["status"] == "confirmed"
        signup_ids.append(signup.json()["id"])

    with capture_postgres_sql() as statements:
        response = court.client.post(
            f"/clubs/{court.club_id}/players/{target_id}/link",
            json={"line_player_id": source["id"]},
        )

    assert response.status_code == 200, response.text
    assert_games_locked_before_writes(statements, game_count=2)
    with get_session() as db:
        for signup_id in signup_ids:
            stored = db.get(DropInRow, signup_id)
            assert stored is not None
            assert stored.brought_by_player_id == target_id


@pytest.mark.postgres
def test_merging_players_locks_affected_games_before_reassigning_signups(
    court: Court,
) -> None:
    season = court.season(two_games=True)
    target = identify(court.client, "Merge destination")
    headers = auth_headers(target["token"])
    assert join_club(court.client, court.club_id, headers).status_code == 200
    signups = [
        court.signup(game["id"], "Merge source") for game in reversed(season["games"])
    ]
    assert all(signup["status"] == "confirmed" for signup in signups)

    with capture_postgres_sql() as statements:
        response = court.client.post(
            f"/clubs/{court.club_id}/players/{target['id']}/merge",
            json={"duplicate_id": signups[0]["player_id"]},
        )

    assert response.status_code == 200, response.text
    with get_session() as db:
        for signup in signups:
            stored = db.get(DropInRow, signup["id"])
            assert stored is not None
            assert stored.player_id == target["id"]
        db.execute(delete(PlayerRow).where(PlayerRow.id == signups[0]["player_id"]))
        db.commit()
    assert_games_locked_before_writes(statements, game_count=2)

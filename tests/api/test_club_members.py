import pytest
from sqlalchemy import select

from tests.api.factories import (
    assert_games_locked_before_writes,
    capture_postgres_sql,
)
from tests.api.postgres_fixtures import Court
from tests.api.postgres_fixtures import court as court
from volleyflow.db.engine import get_session
from volleyflow.db.models import PLAYING, DropInRow


@pytest.mark.postgres
def test_linking_account_locks_affected_games_before_reassigning_guest_signups(
    court: Court,
) -> None:
    with court.seed() as seed:
        season = seed.season(two_games=True)
        target_id = season.member_ids[0]
        source = seed.player("Link source", identified=True)
        assert source.line_user_id is not None
        signups = seed.signups(
            season,
            [(game_id, "Link guest", PLAYING) for game_id in reversed(season.game_ids)],
            brought_by=source.id,
        )
        assert all(signup.status == PLAYING for signup in signups)
        signup_ids = [signup.id for signup in signups]

    with capture_postgres_sql() as statements:
        response = court.client.post(
            f"/clubs/{court.club_id}/players/{target_id}/link",
            json={"line_player_id": source.id},
        )

    assert response.status_code == 200, response.text
    assert_games_locked_before_writes(statements, game_count=2)
    with get_session() as db:
        stored_signups = {
            row.id: row
            for row in db.scalars(select(DropInRow).where(DropInRow.id.in_(signup_ids)))
        }
        for signup_id in signup_ids:
            stored = stored_signups.get(signup_id)
            assert stored is not None
            assert stored.brought_by_player_id == target_id


@pytest.mark.postgres
def test_merging_players_locks_affected_games_before_reassigning_signups(
    court: Court,
) -> None:
    with court.seed() as seed:
        season = seed.season(two_games=True)
        target = seed.player("Merge destination", identified=True)
        assert target.line_user_id is not None
        signups = seed.signups(
            season,
            [
                (game_id, "Merge source", PLAYING)
                for game_id in reversed(season.game_ids)
            ],
        )
        assert all(signup.status == PLAYING for signup in signups)

    with capture_postgres_sql() as statements:
        response = court.client.post(
            f"/clubs/{court.club_id}/players/{target.id}/merge",
            json={"duplicate_id": signups[0].player_id},
        )

    assert response.status_code == 200, response.text
    with get_session() as db:
        stored_signups = {
            row.id: row
            for row in db.scalars(
                select(DropInRow).where(
                    DropInRow.id.in_([signup.id for signup in signups])
                )
            )
        }
        for signup in signups:
            stored = stored_signups.get(signup.id)
            assert stored is not None
            assert stored.player_id == target.id
    assert_games_locked_before_writes(statements, game_count=2)

import pytest

from tests.api.factories import assert_games_locked_before_writes, capture_postgres_sql
from tests.api.postgres_fixtures import Court
from tests.api.postgres_fixtures import court as court
from volleyflow.db.models import PLAYING, QUEUED


@pytest.mark.postgres
def test_capacity_increase_locks_games_before_updating_drop_ins(court: Court) -> None:
    with court.seed() as seed:
        season = seed.season(two_games=True)
        first, second = season.game_ids
        playing, queued, other = seed.signups(
            season,
            [
                (first, "Nimvox", PLAYING),
                (first, "Tivrax", QUEUED),
                (second, "Vaskel", PLAYING),
            ],
        )
        assert playing.status == PLAYING
        assert queued.status == QUEUED
        assert other.status == PLAYING

    with capture_postgres_sql() as statements:
        response = court.client.patch(f"/seasons/{season.id}", json={"capacity": 3})

    assert response.status_code == 200, response.text
    assert_games_locked_before_writes(statements, game_count=2)
    assert any(
        sql.startswith("UPDATE drop_ins SET charged_amount=") for sql, _ in statements
    )


@pytest.mark.postgres
def test_season_deletion_locks_games_before_deleting_attendance(court: Court) -> None:
    with court.seed() as seed:
        season = seed.season(two_games=True)
        assert seed.signup(season, season.game_ids[0], "Quorvex").status == PLAYING

    with capture_postgres_sql() as statements:
        response = court.client.delete(f"/seasons/{season.id}")

    assert response.status_code == 204, response.text
    assert_games_locked_before_writes(statements, game_count=2)
    deleted = [
        sql.split()[2] for sql, _ in statements if sql.startswith("DELETE FROM ")
    ]
    assert deleted.index("drop_ins") < deleted.index("games") < deleted.index("seasons")

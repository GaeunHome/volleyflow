import pytest

from tests.api.factories import assert_games_locked_before_writes, capture_postgres_sql
from tests.api.postgres_fixtures import Court
from tests.api.postgres_fixtures import court as court
from volleyflow.db.engine import get_session
from volleyflow.db.models import PLAYING, DropInRow


@pytest.mark.postgres
def test_adding_fixed_member_locks_cancelled_games_before_absorbing_signups(
    court: Court,
) -> None:
    with court.seed() as seed:
        season = seed.season(two_games=True)
        cancelled_game = season.game_ids[0]
        signup = seed.signup(season, cancelled_game, "Quorvex")
        assert signup.status == PLAYING

    assert (
        court.client.post(
            f"/games/{cancelled_game}/cancel", json={"refunded": False}
        ).status_code
        == 200
    )

    with capture_postgres_sql() as statements:
        response = court.client.post(
            f"/seasons/{season.id}/members", json={"player_name": "Quorvex"}
        )

    assert response.status_code == 200, response.text
    assert_games_locked_before_writes(statements, game_count=2)
    with get_session() as db:
        stored = db.get(DropInRow, signup.id)
        assert stored is not None
        assert stored.absorbed_at is not None

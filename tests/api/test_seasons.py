import pytest

from tests.api.factories import assert_games_locked_before_writes, capture_postgres_sql
from tests.api.test_p1_concurrency import Court
from tests.api.test_p1_concurrency import court as _court

court = _court


@pytest.mark.postgres
def test_capacity_increase_locks_games_before_updating_drop_ins(court: Court) -> None:
    season = court.season(two_games=True)
    first, second = (game["id"] for game in season["games"])
    assert court.signup(first, "Nimvox")["status"] == "confirmed"
    assert court.signup(first, "Tivrax")["status"] == "waitlisted"
    assert court.signup(second, "Vaskel")["status"] == "confirmed"
    with capture_postgres_sql() as statements:
        response = court.client.patch(f"/seasons/{season['id']}", json={"capacity": 3})

    assert response.status_code == 200, response.text
    assert_games_locked_before_writes(statements, game_count=2)
    assert any(
        sql.startswith("UPDATE drop_ins SET charged_amount=") for sql, _ in statements
    )


@pytest.mark.postgres
def test_season_deletion_locks_games_before_deleting_attendance(court: Court) -> None:
    season = court.season(two_games=True)
    assert court.signup(season["games"][0]["id"], "Quorvex")["status"] == "confirmed"

    with capture_postgres_sql() as statements:
        response = court.client.delete(f"/seasons/{season['id']}")

    assert response.status_code == 204, response.text
    assert_games_locked_before_writes(statements, game_count=2)
    deleted = [
        sql.split()[2] for sql, _ in statements if sql.startswith("DELETE FROM ")
    ]
    assert deleted.index("drop_ins") < deleted.index("games") < deleted.index("seasons")

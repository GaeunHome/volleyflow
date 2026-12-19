from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from tests.api.factories import (
    assert_games_locked_before_writes,
    capture_postgres_sql,
    create_club,
    start_season,
)
from tests.api.postgres_fixtures import Court
from tests.api.postgres_fixtures import court as court
from volleyflow.db.models import PLAYING


def test_club_deletion_with_a_season_payment_preserves_the_receipt(
    client: TestClient,
) -> None:
    club_id = create_club(client)["id"]
    unpaid = start_season(client, club_id=club_id)
    paid = start_season(client, club_id=club_id, game_dates=["2031-09-02"])
    player_id = paid["member_ids"][0]
    player_path = f"/clubs/{club_id}/players/{player_id}"
    payment = client.post(
        f"{player_path}/payments", json={"amount": "500", "season_id": paid["id"]}
    )
    assert payment.status_code == 200, payment.text

    response = client.delete(f"/clubs/{club_id}")

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == (
        "A season in this club has payments recorded — the club can't be deleted"
    )
    assert client.get(f"/clubs/{club_id}").status_code == 200
    for season in (unpaid, paid):
        assert client.get(f"/seasons/{season['id']}").status_code == 200
    ledger = client.get(f"{player_path}/ledger")
    assert ledger.status_code == 200, ledger.text
    assert payment.json() in ledger.json()["entries"]


@pytest.mark.postgres
def test_club_deletion_locks_club_and_seasons_before_checking_payments(
    court: Court,
) -> None:
    with court.seed() as seed:
        seed.season()
        paid = seed.season()
        [player_id] = paid.member_ids
        payment = seed.payment(player_id, Decimal("500"), season_id=paid.id)
        assert payment.amount == Decimal("500")
        assert payment.season_id == paid.id

    with capture_postgres_sql() as statements:
        response = court.client.delete(f"/clubs/{court.club_id}")

    assert response.status_code == 400, response.text
    decision_steps: list[str] = []
    for sql, rows in statements:
        assert not sql.startswith(("INSERT ", "UPDATE ", "DELETE "))
        if sql.endswith("FOR NO KEY UPDATE") and "FROM clubs " in sql:
            decision_steps.append("club lock")
        elif sql.endswith("FOR UPDATE"):
            assert "FROM seasons " in sql
            assert sql.endswith("ORDER BY seasons.id FOR UPDATE")
            assert rows == 2
            decision_steps.append("season locks")
        elif "FROM ledger_entries " in sql:
            assert "ledger_entries.entry_type" in sql
            assert rows == 1
            decision_steps.append("payment check")
    assert decision_steps == ["club lock", "season locks", "payment check"]


@pytest.mark.postgres
def test_club_deletion_locks_games_across_seasons_before_deleting_attendance(
    court: Court,
) -> None:
    with court.seed() as seed:
        first = seed.season(two_games=True)
        second = seed.season()
        for season in (first, second):
            signup = seed.signup(season, season.game_ids[0], "Quorvex")
            assert signup.status == PLAYING

    with capture_postgres_sql() as statements:
        response = court.client.delete(f"/clubs/{court.club_id}")

    assert response.status_code == 204, response.text
    assert_games_locked_before_writes(statements, game_count=3)
    deleted = [
        sql.split()[2]
        for sql, _ in statements
        if sql.startswith(("DELETE FROM drop_ins ", "DELETE FROM games "))
    ]
    assert deleted == ["drop_ins", "games", "drop_ins", "games"]

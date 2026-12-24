"""A number or text the database cannot hold is the request's fault: it is
refused, and never stored among the app's own crashes."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from tests.api.factories import create_club
from tests.api.postgres_fixtures import Court
from tests.api.postgres_fixtures import court as court
from volleyflow.db.models import ClubRow, ErrorEventRow

PAST_INTEGER = 2**31


def test_a_value_the_database_refuses_is_a_refusal_not_a_crash(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_club(client)
    real_get = db_session.get

    def out_of_range(model: type, *args: object, **kwargs: object) -> object:
        if model is ClubRow:
            raise DataError("SELECT", {}, ValueError("integer out of range"))
        return real_get(model, *args, **kwargs)

    monkeypatch.setattr(db_session, "get", out_of_range)

    response = client.get(f"/clubs/{PAST_INTEGER}")

    assert response.status_code == 422
    assert response.json() == {"detail": "A value in the request is out of range"}
    assert db_session.query(ErrorEventRow).count() == 0


@pytest.mark.postgres
def test_postgres_refuses_an_id_past_the_integer_range(court: Court) -> None:
    response = court.client.get(f"/clubs/{PAST_INTEGER}")

    assert response.status_code == 422


@pytest.mark.postgres
def test_postgres_refuses_text_with_a_nul_in_it(court: Court) -> None:
    response = court.client.post(
        f"/clubs/{court.club_id}/guests", json={"name": "Bob\x00"}
    )

    assert response.status_code == 422

from collections.abc import Iterator

import pytest
from sqlalchemy import event, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from tests.api.factories import auth_headers, capture_postgres_sql, identify, join_club
from tests.api.test_p1_concurrency import Court
from tests.api.test_p1_concurrency import court as _court
from volleyflow.api.dependencies import get_db
from volleyflow.api.main import app
from volleyflow.db.engine import get_engine, get_session
from volleyflow.db.models import ClubMemberRow

pytestmark = pytest.mark.postgres
court = _court


@pytest.fixture(params=[("confirmed", "drop-ins"), ("waitlisted", "waitlist")])
def guest_cancellation(
    court: Court, request: pytest.FixtureRequest
) -> tuple[str, int, dict[str, str]]:
    signup_status, route = request.param
    game_id = court.season()["games"][0]["id"]
    if signup_status == "waitlisted":
        assert court.signup(game_id, "Other player")["status"] == "confirmed"
    bringer = identify(court.client, "Guest's bringer")
    headers = auth_headers(bringer["token"])
    assert join_club(court.client, court.club_id, headers).status_code == 200
    signup = court.client.post(
        "/drop-ins", json={"game_id": game_id, "player_name": "Guest"}, headers=headers
    )
    assert signup.status_code == 200, signup.text
    assert signup.json()["status"] == signup_status
    return f"/{route}/{signup.json()['id']}/cancel", bringer["id"], headers


def test_removed_member_cannot_cancel_a_guest_before_taking_locks(
    court: Court, guest_cancellation: tuple[str, int, dict[str, str]]
) -> None:
    path, bringer_id, headers = guest_cancellation
    removed = court.client.delete(f"/clubs/{court.club_id}/members/{bringer_id}")
    assert removed.status_code == 204, removed.text

    try:
        assert (
            court.client.get(f"/clubs/{court.club_id}", headers=headers).status_code
            == 403
        )
        with capture_postgres_sql() as statements:
            response = court.client.post(path, headers=headers)

        assert response.status_code == 403, response.text
        assert all("FOR NO KEY UPDATE" not in sql for sql, _ in statements)
        assert court.client.post(path).status_code == 200
    finally:
        assert join_club(court.client, court.club_id, headers).status_code == 200


def test_guest_cancellation_rechecks_revoked_access_under_the_club_lock(
    court: Court,
    guest_cancellation: tuple[str, int, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, bringer_id, headers = guest_cancellation
    revoked = False

    def session_with_cached_membership() -> Iterator[Session]:
        with get_session() as db:
            membership = db.get(ClubMemberRow, (court.club_id, bringer_id))
            assert membership is not None
            assert membership.status == "active"
            yield db

    def revoke_before_lock(
        _conn: Connection, _cursor: object, sql: str, *_args: object
    ) -> None:
        nonlocal revoked
        if revoked or "FROM clubs" not in sql or "FOR NO KEY UPDATE" not in sql:
            return
        revoked = True
        with get_session() as db:
            db.execute(
                update(ClubMemberRow)
                .where(
                    ClubMemberRow.club_id == court.club_id,
                    ClubMemberRow.player_id == bringer_id,
                )
                .values(status="pending")
            )
            db.commit()

    engine = get_engine()
    with monkeypatch.context() as request_patch:
        request_patch.setitem(
            app.dependency_overrides, get_db, session_with_cached_membership
        )
        event.listen(engine, "before_cursor_execute", revoke_before_lock)
        try:
            response = court.client.post(path, headers=headers)
        finally:
            event.remove(engine, "before_cursor_execute", revoke_before_lock)

    assert revoked
    assert response.status_code == 403, response.text
    assert court.client.post(path).status_code == 200

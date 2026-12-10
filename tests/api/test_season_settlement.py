from collections.abc import Iterator

import pytest
from sqlalchemy import delete, event, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from tests.api.factories import auth_headers, identify
from tests.api.test_p1_concurrency import Court
from tests.api.test_p1_concurrency import court as _court
from volleyflow.api.dependencies import get_db
from volleyflow.api.main import app
from volleyflow.db.engine import get_engine, get_session
from volleyflow.db.models import ClubMemberRow, PlayerRow, SeasonRow

pytestmark = pytest.mark.postgres
court = _court


def test_denied_settlement_returns_403_while_club_balance_is_locked(
    court: Court, monkeypatch: pytest.MonkeyPatch
) -> None:
    season = court.season()
    outsider = identify(court.client, "Quorvex")
    path = f"/seasons/{season['id']}/settle"
    headers = auth_headers(outsider["token"])
    assert court.client.post(path, headers=headers, json={}).status_code == 403

    def short_timeout() -> Iterator[Session]:
        with get_session() as db:
            db.execute(text("SET LOCAL lock_timeout = '250ms'"))
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, short_timeout)
    try:
        with get_session() as db:
            db.execute(
                text("SELECT id FROM clubs WHERE id = :id FOR NO KEY UPDATE"),
                {"id": court.club_id},
            )
            response = court.client.post(path, headers=headers, json={})

        assert response.status_code == 403, response.text
    finally:
        with get_session() as db:
            db.execute(delete(PlayerRow).where(PlayerRow.id == outsider["id"]))
            db.commit()


def test_organizer_role_revoked_before_settlement_lock_denies_write(
    court: Court,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    season = court.season()
    revoked = []
    engine = get_engine()

    def hold_membership_in_session() -> Iterator[Session]:
        with get_session() as db:
            membership = db.get(ClubMemberRow, (court.club_id, court.organizer_id))
            assert membership is not None
            yield db

    def revoke_before_lock(
        _conn: Connection, _cursor: object, statement: str, *_args: object
    ) -> None:
        if (
            revoked
            or "FROM clubs" not in statement
            or "FOR NO KEY UPDATE" not in statement
        ):
            return
        revoked.append(True)
        with get_session() as db:
            db.execute(
                update(ClubMemberRow)
                .where(
                    ClubMemberRow.club_id == court.club_id,
                    ClubMemberRow.player_id == court.organizer_id,
                )
                .values(role="member")
            )
            db.commit()

    monkeypatch.setitem(app.dependency_overrides, get_db, hold_membership_in_session)
    event.listen(engine, "before_cursor_execute", revoke_before_lock)
    try:
        response = court.client.post(f"/seasons/{season['id']}/settle", json={})
    finally:
        event.remove(engine, "before_cursor_execute", revoke_before_lock)

    assert revoked
    assert response.status_code == 403, response.text
    with get_session() as db:
        stored = db.get(SeasonRow, season["id"])
        assert stored is not None
        assert stored.settled_at is None

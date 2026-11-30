"""Shared fixtures.

Most DB-touching tests use an in-memory SQLite database: fast, no
network, a fresh schema per test. A handful of tests marked `postgres`
run against the real Neon database instead, to catch anything SQLite
lets slide (see pyproject.toml's marker registration).
"""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from volleyflow.db.models import Base
from volleyflow.notify import reminders

SentMessages = list[tuple[str, str]]


@pytest.fixture(autouse=True)
def sent_messages(monkeypatch: pytest.MonkeyPatch) -> SentMessages:
    """Every LINE push a test triggers, captured rather than sent.

    Autouse across the whole suite, not just tests/notify, because the
    API routes push on their own now: promoting somebody off the waitlist
    tells them, and settling a season tells every member. Without a patch
    that reaches those tests, each one would call line_client, ask for
    LINE_CHANNEL_ACCESS_TOKEN, and raise KeyError *inside the notifier's
    own `except Exception`* — so the suite would stay green while the
    push never happened at all.

    Patched on `reminders`, where the name is bound. `from ... import
    push_to_user` copies the reference, so patching line_client itself
    would leave that copy untouched — the same trap tests/api/conftest.py
    records for verify_id_token.
    """
    sent: SentMessages = []

    def fake_push_to_user(user_id: str, text: str) -> None:
        sent.append((user_id, text))

    monkeypatch.setattr(reminders, "push_to_user", fake_push_to_user)
    return sent


@pytest.fixture
def sqlite_engine() -> Iterator[Engine]:
    # check_same_thread=False + StaticPool: API tests run the route inside
    # a worker thread (that's how FastAPI's TestClient works), but plain
    # in-memory SQLite is thread-affine and a fresh connection means a
    # fresh, empty :memory: database. StaticPool keeps exactly one
    # connection alive and shares it across threads.
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # SQLite parses REFERENCES and then ignores it: foreign keys are off
    # unless every connection asks for them. Without this the suite would
    # happily write rows pointing at players that don't exist, and the
    # first sign would be a foreign-key 500 from Postgres in production. A
    # test database that enforces less than the real one certifies bugs.
    @event.listens_for(engine, "connect")
    def _enforce_foreign_keys(connection: Any, _record: Any) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def _invite_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gets an invite secret of its own.

    Invite tokens refuse to be signed without one outside local sign-in
    (see api/invites.py), and that refusal is correct — the fallback key
    is public. Tests that care about the missing-secret case remove this
    themselves.
    """
    monkeypatch.setenv("INVITE_TOKEN_SECRET", "test-invite-secret")


@pytest.fixture
def db_session(sqlite_engine: Engine) -> Iterator[Session]:
    with Session(sqlite_engine) as session:
        yield session

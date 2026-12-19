"""Exercise the ledger reference revision against its predecessor schema."""

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from threading import Event
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import pytest
from alembic.config import Config
from psycopg import Error
from sqlalchemy import (
    Connection,
    Engine,
    create_engine,
    event,
    func,
    insert,
    select,
    text,
)
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from alembic import command
from volleyflow.api.routes.clubs import list_clubs
from volleyflow.api.routes.money import record_payment, reverse_payment
from volleyflow.api.schemas import PaymentCreate
from volleyflow.db.engine import get_engine
from volleyflow.db.models import (
    PLAYING,
    ClubMemberRow,
    ClubRow,
    DropInRow,
    GameRow,
    LedgerEntryRow,
    PlayerRow,
    SeasonRow,
)
from volleyflow.ledger import EntryType

_PREVIOUS = "b5d2f8c1e930"
_REVISION = "4e2b6c8d1f35"
_CONSTRAINTS = {
    "fk_ledger_entries_season_club",
    "fk_ledger_entries_game_season",
    "ck_ledger_entries_game_requires_season",
}

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        os.environ.get("VOLLEYFLOW_MIGRATION_TESTS") != "1",
        reason=(
            "The ledger-reference revision is deployed. Its predecessor-schema and "
            "traffic checks rebuild schemas, so run them explicitly on disposable "
            "Postgres with VOLLEYFLOW_MIGRATION_TESTS=1."
        ),
    ),
]


@pytest.fixture
def previous_schema() -> Iterator[tuple[Connection, Config]]:
    schema = f"ledger_migration_{uuid4().hex}"
    with get_engine().connect() as connection:
        # The transaction owns both the schema and its search path.
        connection.execute(CreateSchema(schema))
        connection.execute(
            text("SELECT set_config('search_path', :schema, true)"), {"schema": schema}
        )
        config = Config()
        config.set_main_option("script_location", "alembic")
        config.attributes["connection"] = connection
        command.upgrade(config, _PREVIOUS)
        yield connection, config


@pytest.fixture
def payments(previous_schema: tuple[Connection, Config]) -> list[dict[str, object]]:
    connection, _ = previous_schema
    now = datetime(2026, 9, 22)
    with Session(connection) as db:
        club = ClubRow(name="Quartz", created_at=now)
        other_club = ClubRow(name="Cairn", created_at=now)
        player = PlayerRow(name="Nimvo")
        db.add_all([club, other_club, player])
        db.flush()
        season = SeasonRow(club_id=club.id, total_venue_cost=Decimal("1000"))
        other_season = SeasonRow(club_id=club.id, total_venue_cost=Decimal("1000"))
        db.add_all([season, other_season])
        db.flush()
        game = GameRow(season_id=season.id, date=now.date())
        db.add(game)
        db.flush()
        payment = {
            "club_id": club.id,
            "player_id": player.id,
            "entry_type": EntryType.PAYMENT,
            "amount": Decimal("125"),
            "recorded_at": now,
        }
        return [
            {**payment, "club_id": other_club.id, "season_id": season.id},
            {**payment, "season_id": other_season.id, "game_id": game.id},
            {**payment, "game_id": game.id},
            {**payment, "client_token": "quartz-seasonless"},
            {**payment, "season_id": season.id, "game_id": game.id},
        ]


def _ledger_constraints(connection: Connection) -> dict[str, bool]:
    rows = connection.execute(
        text("""
        SELECT conname, convalidated FROM pg_constraint
        WHERE conrelid = 'ledger_entries'::regclass
        """)
    )
    return dict(rows.all())


def _version(connection: Connection) -> str | None:
    return connection.scalar(text("SELECT version_num FROM alembic_version"))


@pytest.mark.parametrize("downgrade", [False, True], ids=["upgrade", "downgrade"])
def test_migration_inside_a_transaction_preserves_lock_timeout(
    previous_schema: tuple[Connection, Config], downgrade: bool
) -> None:
    connection, config = previous_schema
    if downgrade:
        command.upgrade(config, _REVISION)
    connection.execute(text("SET LOCAL lock_timeout = '250ms'"))

    if downgrade:
        command.downgrade(config, _PREVIOUS)
    else:
        command.upgrade(config, _REVISION)

    assert connection.scalar(text("SHOW lock_timeout")) == "250ms"


@pytest.mark.parametrize(
    ("invalid_rows", "counts"),
    [
        ((0,), (1, 0, 0)),
        ((1,), (0, 1, 0)),
        ((2,), (0, 0, 1)),
        ((0, 1, 2, 2), (1, 1, 2)),
    ],
    ids=["wrong-club", "wrong-season", "missing-season", "mixed"],
)
def test_upgrade_with_invalid_legacy_payments_aborts_with_counts_only(
    previous_schema: tuple[Connection, Config],
    payments: list[dict[str, object]],
    invalid_rows: tuple[int, ...],
    counts: tuple[int, int, int],
) -> None:
    connection, config = previous_schema
    connection.execute(insert(LedgerEntryRow), payments[3])
    for index in invalid_rows:
        connection.execute(insert(LedgerEntryRow), payments[index])

    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        command.upgrade(config, _REVISION)

    original = error.value.orig
    assert isinstance(original, Error)
    season_club, game_season, game_without_season = counts
    assert original.diag.message_primary == (
        f"Ledger reference violations: season_club={season_club}, "
        f"game_season={game_season}, game_without_season={game_without_season}"
    )
    assert original.diag.message_detail is None
    assert _version(connection) == _PREVIOUS
    assert _CONSTRAINTS.isdisjoint(_ledger_constraints(connection))
    assert connection.scalar(select(func.count()).select_from(LedgerEntryRow)) == (
        len(invalid_rows) + 1
    )


def test_upgrade_with_valid_payments_enforces_references_and_downgrade_preserves_rows(
    previous_schema: tuple[Connection, Config], payments: list[dict[str, object]]
) -> None:
    connection, config = previous_schema
    connection.execute(insert(LedgerEntryRow), payments[3])
    token_index = text("SELECT to_regclass('uq_ledger_entries_client_token')::oid")
    index_oid = connection.scalar(token_index)
    assert index_oid is not None

    command.upgrade(config, _REVISION)

    constraints = _ledger_constraints(connection)
    assert _version(connection) == _REVISION
    assert all(constraints[name] is False for name in _CONSTRAINTS)
    for payment, constraint in zip(
        payments[:3],
        (
            "fk_ledger_entries_season_club",
            "fk_ledger_entries_game_season",
            "ck_ledger_entries_game_requires_season",
        ),
        strict=True,
    ):
        with pytest.raises(IntegrityError) as error, connection.begin_nested():
            connection.execute(insert(LedgerEntryRow), payment)
        assert isinstance(error.value.orig, Error)
        assert error.value.orig.diag.constraint_name == constraint

    connection.execute(insert(LedgerEntryRow), payments[4])
    assert connection.scalar(token_index) == index_oid
    command.downgrade(config, _PREVIOUS)

    assert _version(connection) == _PREVIOUS
    assert _CONSTRAINTS.isdisjoint(_ledger_constraints(connection))
    assert connection.scalar(token_index) == index_oid
    assert connection.scalar(select(func.count()).select_from(LedgerEntryRow)) == 2


@pytest.fixture
def live_schema() -> Iterator[Engine]:
    schema = f"ledger_live_{uuid4().hex}"
    admin = get_engine()
    with admin.begin() as connection:
        connection.execute(CreateSchema(schema))
    engine = create_engine(
        admin.url,
        connect_args={"options": f"-csearch_path={schema} -cstatement_timeout=8000"},
    )
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))


def _migrate_live_schema(
    engine: Engine, target: str, *, downgrade: bool = False
) -> None:
    with engine.connect() as connection:
        _migrate_connection(connection, target, downgrade=downgrade)


def _migrate_connection(
    connection: Connection, target: str, *, downgrade: bool
) -> None:
    config = Config()
    config.set_main_option("script_location", "alembic")
    config.attributes["connection"] = connection
    action = command.downgrade if downgrade else command.upgrade
    action(config, target)


def _seed_live_payment(engine: Engine) -> tuple[int, int, int, int, int]:
    now = datetime(2026, 1, 1)
    with Session(engine) as db, db.begin():
        club = ClubRow(name="Quartz", created_at=now)
        actor = PlayerRow(name="Nimvo")
        db.add_all([club, actor])
        db.flush()
        season = SeasonRow(club_id=club.id, total_venue_cost=Decimal("100"))
        db.add_all(
            [
                season,
                ClubMemberRow(
                    club_id=club.id,
                    player_id=actor.id,
                    role="organizer",
                    joined_at=now,
                ),
            ]
        )
        db.flush()
        game = GameRow(season_id=season.id, date=now.date())
        payment = LedgerEntryRow(
            club_id=club.id,
            player_id=actor.id,
            season_id=season.id,
            entry_type=EntryType.PAYMENT,
            recorded_at=now,
            amount=Decimal("25"),
        )
        db.add_all([game, payment])
        db.flush()
        db.add(
            DropInRow(
                game_id=game.id,
                player_id=actor.id,
                status=PLAYING,
                queued_at=now,
                signed_up_at=now,
            )
        )
        return club.id, actor.id, season.id, game.id, payment.id


@pytest.mark.parametrize("downgrade", [False, True], ids=["upgrade", "downgrade"])
def test_migration_with_an_open_club_list_read_commits(
    live_schema: Engine, downgrade: bool
) -> None:
    start, target = (_REVISION, _PREVIOUS) if downgrade else (_PREVIOUS, _REVISION)
    _migrate_live_schema(live_schema, start)
    club_id, actor_id, *_ = _seed_live_payment(live_schema)

    with Session(live_schema) as reader:
        actor = reader.get(PlayerRow, actor_id)
        assert actor is not None
        assert [club.id for club in list_clubs(reader, actor)] == [club_id]
        locks = reader.execute(
            text("""
                SELECT relation, mode FROM pg_locks
                WHERE pid = pg_backend_pid() AND granted
                    AND relation IN ('clubs'::regclass, 'seasons'::regclass,
                                     'games'::regclass, 'ledger_entries'::regclass)
                """)
        ).all()
        assert locks == [
            (reader.scalar(text("SELECT 'clubs'::regclass::oid")), "AccessShareLock")
        ]

        _migrate_live_schema(live_schema, target, downgrade=downgrade)

        assert reader.in_transaction()
        with live_schema.connect() as observer:
            assert _version(observer) == target


def _assert_live_revision(engine: Engine, revision: str) -> None:
    with engine.connect() as connection:
        assert _version(connection) == revision
        constraints = connection.execute(
            text("""
                SELECT conname
                FROM pg_constraint
                WHERE conrelid IN (
                    'seasons'::regclass, 'games'::regclass, 'ledger_entries'::regclass
                )
                """)
        ).scalars()
        migration_constraints = _CONSTRAINTS | {
            "uq_seasons_id_club_id",
            "uq_games_id_season_id",
        }
        assert migration_constraints.intersection(constraints) == (
            migration_constraints if revision == _REVISION else set()
        )
        assert connection.scalar(select(func.count()).select_from(LedgerEntryRow)) == 2


def _assert_lock_timeout(error: DBAPIError) -> None:
    assert isinstance(error.orig, Error)
    assert error.orig.sqlstate == "55P03"
    assert "lock timeout" in error.orig.diag.message_primary


@pytest.mark.parametrize(
    ("operation", "first_table", "downgrade"),
    [
        pytest.param("game-payment", "games", False, id="upgrade-game-payment"),
        pytest.param("season-undo", "ledger_entries", False, id="upgrade-season-undo"),
        pytest.param("season-payment", "seasons", True, id="downgrade-season-payment"),
    ],
)
@pytest.mark.parametrize("hold_request", [False, True], ids=["continue", "timeout"])
def test_migration_during_payment_traffic_completes_or_times_out_cleanly(
    live_schema: Engine,
    operation: str,
    first_table: str,
    downgrade: bool,
    hold_request: bool,
) -> None:
    start, target = (_REVISION, _PREVIOUS) if downgrade else (_PREVIOUS, _REVISION)
    _migrate_live_schema(live_schema, start)
    club_id, actor_id, season_id, game_id, payment_id = _seed_live_payment(live_schema)
    request_read = Event()
    resume_request = Event()
    migration_started = Event()
    lock_deadline = 0.0
    request_commit_started = 0.0
    migration_timed_out = hold_request
    backend_pids: dict[str, int] = {}

    def pause_after_read(
        _db: Connection, _cursor: Any, statement: str, *_args: Any
    ) -> None:
        if not request_read.is_set() and f"FROM {first_table} " in " ".join(
            statement.split()
        ):
            request_read.set()
            assert resume_request.wait(10)

    def observe_locks(
        _db: Connection, _cursor: Any, statement: str, *_args: Any
    ) -> None:
        nonlocal lock_deadline
        if not migration_started.is_set() and "LOCK TABLE" in statement:
            lock_deadline = monotonic() + 3
            migration_started.set()

    def observe_commit(_db: Connection) -> None:
        nonlocal request_commit_started
        request_commit_started = monotonic()

    def make_request() -> None:
        with Session(live_schema) as db:
            connection = db.connection()
            backend_pids["request"] = (
                connection.connection.driver_connection.info.backend_pid
            )
            event.listen(connection, "after_cursor_execute", pause_after_read)
            event.listen(connection, "commit", observe_commit)
            actor = db.get(PlayerRow, actor_id)
            assert actor is not None
            if operation == "season-undo":
                reverse_payment(payment_id, db, actor)
            else:
                payload = PaymentCreate(
                    amount=Decimal("25"),
                    season_id=season_id,
                    game_id=game_id if operation == "game-payment" else None,
                )
                record_payment(club_id, actor_id, payload, db, actor)

    with (
        live_schema.connect() as migration_connection,
        get_engine()
        .connect()
        .execution_options(isolation_level="AUTOCOMMIT") as monitor,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        backend_pids["migration"] = (
            migration_connection.connection.driver_connection.info.backend_pid
        )
        backend_pids["monitor"] = monitor.connection.driver_connection.info.backend_pid
        event.listen(migration_connection, "before_cursor_execute", observe_locks)
        request = pool.submit(make_request)
        try:
            assert request_read.wait(8)
            migration = pool.submit(
                _migrate_connection, migration_connection, target, downgrade=downgrade
            )
            assert migration_started.wait(8)
            if hold_request:
                with pytest.raises(DBAPIError) as error:
                    migration.result(timeout=8)
                _assert_lock_timeout(error.value)
            else:
                waiting = text("""
                    SELECT wait_event, pg_blocking_pids(pid)
                    FROM pg_stat_activity WHERE pid = :migration
                    """)
                observations = []
                while monotonic() < lock_deadline:
                    observed = monitor.execute(waiting, backend_pids).one_or_none()
                    observations.append(observed)
                    if observed is not None:
                        wait_event, blocking_pids = observed
                        if (
                            backend_pids["request"] in blocking_pids
                            or wait_event == "PgSleep"
                        ):
                            break
                    sleep(0.02)
                else:
                    pytest.fail(
                        f"Migration never waits on the request: pids={backend_pids}, "
                        f"(wait_event, blocking_pids) observations={observations}"
                    )
        finally:
            resume_request.set()
        request.result(timeout=10)
        if not hold_request:
            try:
                migration.result(timeout=10)
            except DBAPIError as error:
                _assert_lock_timeout(error)
                # A request with enough round trips can exhaust the lock budget
                # even after it resumes. Require success if it commits in time.
                assert request_commit_started >= lock_deadline, (
                    "Migration times out despite a commit within its lock budget: "
                    f"commit={request_commit_started}, deadline={lock_deadline}"
                )
                migration_timed_out = True

    if migration_timed_out:
        _assert_live_revision(live_schema, start)
        _migrate_live_schema(live_schema, target, downgrade=downgrade)
    _assert_live_revision(live_schema, target)

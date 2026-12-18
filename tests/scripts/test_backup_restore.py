"""backup_db.py / restore_db.py: the restore drill that answers
("Neon keeps backups; nobody has ever tried restoring one").

Most of this runs against in-memory SQLite, monkeypatching each script's
get_engine so the round trip is exercised without a network — the point
here is the *logic* (JSON round-tripping Decimal/date/enum values, delete
order respecting foreign keys, restoring in dependency order), which
doesn't depend on which database is underneath. The one thing that does
— resyncing an IDENTITY sequence after inserting explicit ids — is
Postgres-only and is skipped entirely against SQLite; `test_restores_a_
real_disaster_on_neon` below is what actually proves that half, against
the real dev branch.
"""

import json
import os
import sys
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, call
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import Connection, Engine, Select, create_engine, event, func, select
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

import scripts.backup_db as backup_db
import scripts.restore_db as restore_db
from volleyflow.db.backup import CORE_TABLES
from volleyflow.db.engine import get_session
from volleyflow.db.models import (
    AbsenceRow,
    AuditEventRow,
    Base,
    ClubMemberRow,
    ClubRow,
    DropInRow,
    ErrorEventRow,
    GameRow,
    LedgerEntryRow,
    PlayerRow,
    ProblemReportRow,
    SeasonMemberRow,
    SeasonRow,
)
from volleyflow.ledger import EntryType
from volleyflow.schedule import GameStatus


@pytest.fixture
def sqlite_db(sqlite_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Engine:
    monkeypatch.setattr(backup_db, "get_engine", lambda: sqlite_engine)
    monkeypatch.setattr(restore_db, "get_engine", lambda: sqlite_engine)
    monkeypatch.setattr(backup_db, "database_url", lambda: "sqlite:///:memory:")
    monkeypatch.setattr(restore_db, "database_url", lambda: "sqlite:///:memory:")
    return sqlite_engine


def _seed(session: Session) -> None:
    # Flushed in three waves, parents before children. models.py declares
    # no relationship(), so the ORM sorts its mappers alphabetically by
    # class name and would otherwise insert absences before players and
    # games, which a database enforcing foreign keys refuses.
    club = ClubRow(id=1, name="測試球隊", created_at=datetime(2026, 1, 1))
    session.add(club)
    session.add(PlayerRow(id=1, name="周恆"))
    session.add(PlayerRow(id=2, name="Alice", gender="female"))
    session.flush()

    session.add(
        ClubMemberRow(
            club_id=1, player_id=1, role="organizer", joined_at=datetime(2026, 1, 1)
        )
    )
    season = SeasonRow(
        id=1,
        club_id=1,
        total_venue_cost=Decimal("10000"),
        capacity=2,
        minimum_roster=1,
        game_start_time=time(18, 30),
    )
    session.add(season)
    session.flush()

    session.add(
        GameRow(
            id=1,
            season_id=1,
            date=date(2026, 8, 18),
            status=GameStatus.SCHEDULED,
            air_conditioned=True,
        )
    )
    session.add(
        GameRow(
            id=2,
            season_id=1,
            date=date(2026, 8, 25),
            status=GameStatus.CANCELLED_REFUNDED,
        )
    )
    session.add(SeasonMemberRow(season_id=1, player_id=2))
    session.flush()

    session.add(
        AbsenceRow(id=1, player_id=2, game_id=1, recorded_at=datetime(2026, 8, 17, 9))
    )
    session.add(
        LedgerEntryRow(
            id=1,
            player_id=2,
            club_id=1,
            entry_type=EntryType.SEASON_FEE_CHARGED,
            amount=Decimal("-5000"),
            recorded_at=datetime(2026, 1, 2),
            season_id=1,
        )
    )
    session.commit()


def _counts(session: Session) -> dict[str, int]:
    return {
        "clubs": session.query(ClubRow).count(),
        "players": session.query(PlayerRow).count(),
        "games": session.query(GameRow).count(),
        "absences": session.query(AbsenceRow).count(),
        "ledger_entries": session.query(LedgerEntryRow).count(),
    }


def test_a_full_dump_and_restore_round_trip_is_lossless(
    sqlite_db: Engine, tmp_path: Path
) -> None:
    with Session(sqlite_db) as session:
        _seed(session)
        before = _counts(session)

    dump_path = tmp_path / "backup.json"
    backup_db.dump(dump_path)

    with Session(sqlite_db) as session:
        # The simulated disaster: everything gone.
        for row in session.query(LedgerEntryRow).all():
            session.delete(row)
        session.commit()
        assert _counts(session)["ledger_entries"] == 0

    restore_db.restore(dump_path)

    with Session(sqlite_db) as session:
        after = _counts(session)
        assert after == before
        entry = session.get(LedgerEntryRow, 1)
        assert entry is not None
        assert entry.amount == Decimal("-5000"), "Decimal survives the JSON round trip"
        game = session.get(GameRow, 2)
        assert game is not None
        assert game.status == GameStatus.CANCELLED_REFUNDED, (
            "enum survives by value, not name"
        )
        absence = session.get(AbsenceRow, 1)
        assert absence is not None
        assert absence.recorded_at == datetime(2026, 8, 17, 9), "datetime survives"


def test_dump_is_readable_plain_json(sqlite_db: Engine, tmp_path: Path) -> None:
    # Not a pickle or anything exotic — a plain JSON file an organizer (or
    # a future script) could open and read without this project's code.
    with Session(sqlite_db) as session:
        _seed(session)

    dump_path = tmp_path / "backup.json"
    backup_db.dump(dump_path)

    raw = json.loads(dump_path.read_text(encoding="utf-8"))
    assert "clubs" in raw
    assert raw["clubs"][0]["name"] == "測試球隊"
    # The wrapped-object encoding for a Decimal, spelled out so a change
    # to it is a deliberate decision, not a silent break.
    assert raw["ledger_entries"][0]["amount"] == {"__decimal__": "-5000"}


def test_postgres_dump_reads_all_tables_in_one_read_only_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = MagicMock(spec=Engine)
    conn = engine.begin.return_value.__enter__.return_value
    conn.dialect.name = "postgresql"
    conn.execute.return_value = []
    monkeypatch.setattr(backup_db, "get_engine", lambda: engine)
    monkeypatch.setattr(
        backup_db, "database_url", lambda: "postgresql://localhost/scratch"
    )

    backup_db.dump(tmp_path / "backup.json")

    engine.begin.assert_called_once_with()
    engine.connect.assert_not_called()
    engine.begin.return_value.__exit__.assert_called_once_with(None, None, None)
    setup, *reads = conn.method_calls
    assert setup == call.exec_driver_sql(
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    )
    for read, table in zip(reads, Base.metadata.sorted_tables, strict=True):
        assert read[0] == "execute"
        assert read.args[0].get_final_froms() == [table]


@pytest.mark.postgres
@pytest.mark.skipif(
    os.environ.get("VOLLEYFLOW_BACKUP_TEST_POSTGRES") != "1",
    reason="Requires the disposable loopback Postgres on port 55446",
)
def test_postgres_dump_hides_commit_between_table_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    url = "postgresql+psycopg://postgres@127.0.0.1:55446/postgres?hostaddr=127.0.0.1"
    schema = f"backup_{uuid4().hex}"
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    clubs = ClubRow.__table__
    seasons = SeasonRow.__table__
    assert Base.metadata.sorted_tables.index(clubs) < Base.metadata.sorted_tables.index(
        seasons
    )
    monkeypatch.setattr(backup_db, "get_engine", lambda: engine)
    monkeypatch.setattr(backup_db, "database_url", lambda: url)

    @event.listens_for(engine, "after_execute")
    def _commit_after_clubs_read(
        conn: Connection, statement: object, *_args: object
    ) -> None:
        if not isinstance(statement, Select) or statement.get_final_froms() != [clubs]:
            return
        assert conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
        assert (
            conn.exec_driver_sql("SHOW transaction_isolation").scalar_one()
            == "repeatable read"
        )
        with engine.begin() as writer:
            writer.execute(
                clubs.insert().values(
                    id=1, name="fixture club", created_at=datetime.now()
                )
            )
            writer.execute(seasons.insert().values(id=1, club_id=1, total_venue_cost=0))

    with engine.begin() as conn:
        conn.execute(CreateSchema(schema))
    try:
        Base.metadata.create_all(engine)
        dump_path = tmp_path / "backup.json"

        backup_db.dump(dump_path)

        data = json.loads(dump_path.read_text(encoding="utf-8"))
        assert data["clubs"] == []
        assert data["seasons"] == []
        event.remove(engine, "after_execute", _commit_after_clubs_read)
        with engine.connect() as conn:
            assert conn.execute(select(clubs.c.id)).scalar_one() == 1
            assert conn.execute(select(seasons.c.club_id)).scalar_one() == 1
    finally:
        with engine.begin() as conn:
            conn.execute(DropSchema(schema, cascade=True))
        engine.dispose()


@pytest.mark.parametrize(
    "shape", ["array", "empty", "partial", "missing", "extra", "non-list", "queue"]
)
def test_restore_with_invalid_dump_stops_before_database_access(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shape: str
) -> None:
    data = {name: [] for name in Base.metadata.tables}
    if shape == "missing":
        data.pop("drop_ins")
    payloads = {
        "array": [],
        "empty": {},
        "partial": {"players": []},
        "missing": data,
        "extra": {**data, "other": []},
        "non-list": {**data, "players": {}},
        "queue": {**data, "waitlist_entries": {}},
    }
    dump_path = tmp_path / "backup.json"
    dump_path.write_text(json.dumps(payloads[shape]), encoding="utf-8")
    get_engine = MagicMock()
    monkeypatch.setattr(restore_db, "get_engine", get_engine)

    with pytest.raises(ValueError, match="Backup must contain"):
        restore_db.restore(dump_path)

    get_engine.assert_not_called()


@pytest.mark.parametrize(
    ("endpoint", "settings", "host", "port", "name"),
    [
        (
            "localhost:55443/scratch",
            {"PGHOST": "other", "PGPORT": "55446", "PGDATABASE": "other"},
            "localhost",
            55443,
            "scratch",
        ),
        ("localhost/scratch", {}, "localhost", 5432, "scratch"),
        (
            "localhost/scratch",
            {"PGPORT": "55446"},
            "localhost",
            55446,
            "scratch",
        ),
        (
            "",
            {"PGHOST": "localhost", "PGPORT": "55446", "PGDATABASE": "scratch"},
            "localhost",
            55446,
            "scratch",
        ),
        (
            "localhost/scratch?host=127.0.0.1&port=55443&dbname=other_scratch",
            {"PGPORT": "55446"},
            "127.0.0.1",
            55443,
            "other_scratch",
        ),
        (
            "localhost/scratch",
            {"PGHOSTADDR": "127.0.0.1"},
            "127.0.0.1",
            5432,
            "scratch",
        ),
    ],
)
def test_restore_dry_run_names_endpoint_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    endpoint: str,
    settings: dict[str, str],
    host: str,
    port: int,
    name: str,
) -> None:
    for name_to_clear in ("PGHOST", "PGHOSTADDR", "PGPORT", "PGDATABASE", "PGSERVICE"):
        monkeypatch.delenv(name_to_clear, raising=False)
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    url = f"postgresql://fixture-user:fixture%40password@{endpoint}"
    if not endpoint:
        url += "/"
    monkeypatch.setattr(restore_db, "database_url", lambda: url)
    monkeypatch.setattr(sys, "argv", ["restore_db.py", "backup.json"])
    get_engine = MagicMock()
    monkeypatch.setattr(restore_db, "get_engine", get_engine)

    assert restore_db.main() == 0

    output = capsys.readouterr().out
    assert f"target host: {host}\n" in output
    assert f"target port: {port}\n" in output
    assert f"target database: {name}\n" in output
    assert "fixture-user" not in output
    assert "password" not in output
    get_engine.assert_not_called()


@pytest.mark.postgres
@pytest.mark.skipif(
    os.environ.get("VOLLEYFLOW_BACKUP_TEST_POSTGRES") != "1",
    reason="Requires the disposable loopback Postgres on port 55446",
)
def test_restore_dry_run_displays_the_port_used_by_libpq(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = "postgresql://postgres@127.0.0.1/postgres?hostaddr=127.0.0.1"
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.setenv("PGPORT", "55446")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setattr(sys, "argv", ["restore_db.py", "backup.json"])
    with psycopg.connect(url) as conn:
        port = conn.execute("SELECT inet_server_port()").fetchone()

    assert restore_db.main() == 0

    assert port == (55446,)
    assert "target port: 55446\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    "query",
    [
        "service=fixture",
        "conninfo=port%3D55446",
        "host=127.0.0.1:55446&host=localhost:5432",
    ],
)
def test_restore_with_ambiguous_endpoint_stops_before_database_access(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], query: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", f"postgresql:///?{query}")
    monkeypatch.setattr(sys, "argv", ["restore_db.py", "backup.json", "--yes"])
    restore = MagicMock()
    monkeypatch.setattr(restore_db, "restore", restore)

    assert restore_db.main() == 1

    assert "target port:" not in capsys.readouterr().out
    restore.assert_not_called()


def test_pre_audit_dump_restores_and_clears_tables_absent_from_backup(
    sqlite_db: Engine, tmp_path: Path
) -> None:
    data = {name: [] for name in CORE_TABLES}
    data["clubs"].append(
        {"id": 7, "name": "Fixture club", "created_at": datetime.now()}
    )
    dump = tmp_path / "backup.json"
    dump.write_text(json.dumps(data, default=backup_db._json_default), encoding="utf-8")
    with sqlite_db.begin() as conn:
        conn.execute(
            ErrorEventRow.__table__.insert().values(
                occurred_at=datetime.now(),
                method="GET",
                path="/fixture",
                error_type="ValueError",
                message="Fixture error",
                location="fixture",
            )
        )

    restore_db.restore(dump)

    with sqlite_db.connect() as conn:
        assert conn.execute(select(ClubRow.name)).scalar_one() == "Fixture club"
        assert conn.execute(select(ErrorEventRow.id)).first() is None


def test_restore_without_yes_is_a_dry_run(
    sqlite_db: Engine, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with Session(sqlite_db) as session:
        _seed(session)
        before = _counts(session)

    dump_path = tmp_path / "backup.json"
    backup_db.dump(dump_path)

    argv = sys.argv
    sys.argv = ["restore_db.py", str(dump_path)]
    try:
        restore_db.main()
    finally:
        sys.argv = argv

    out = capsys.readouterr().out
    assert "dry run only" in out
    with Session(sqlite_db) as session:
        assert _counts(session) == before, "nothing was touched without --yes"


def test_deletes_children_before_parents_and_restores_the_other_way(
    sqlite_db: Engine, tmp_path: Path
) -> None:
    # If this were the wrong order, either the delete pass or the insert
    # pass would fail a foreign key check — SQLite enforces them too once
    # PRAGMA foreign_keys is on, and even without that this proves the
    # data lands intact rather than merely not-erroring.
    with Session(sqlite_db) as session:
        _seed(session)

    dump_path = tmp_path / "backup.json"
    backup_db.dump(dump_path)
    restore_db.restore(dump_path)

    with Session(sqlite_db) as session:
        game = session.get(GameRow, 1)
        assert game is not None
        assert game.season_id == 1
        absence = session.get(AbsenceRow, 1)
        assert absence is not None
        assert absence.game_id == 1


@pytest.mark.postgres
def test_restores_a_real_disaster_on_neon(tmp_path: Path) -> None:
    """The actual drill, against the real dev database: back up, delete
    everything in one table, restore, prove it's back, prove a fresh
    insert afterward doesn't collide with a restored id (the Postgres-only
    half the SQLite tests above can't exercise).
    """
    club_id = 999_990
    # Committed in dependency order, one level at a time, rather than
    # relying on the ORM to topologically sort four unrelated adds in a
    # single flush — it doesn't reliably order across autonomous
    # single-object adds with no relationship() linking them.
    with get_session() as session:
        session.add(
            ClubRow(id=club_id, name="restore drill", created_at=datetime(2026, 1, 1))
        )
        session.add(PlayerRow(id=club_id, name="restore drill organizer"))
        session.commit()
    with get_session() as session:
        session.add(
            ClubMemberRow(
                club_id=club_id,
                player_id=club_id,
                role="organizer",
                joined_at=datetime(2026, 1, 1),
            )
        )
        session.add(
            LedgerEntryRow(
                id=club_id,
                player_id=club_id,
                club_id=club_id,
                entry_type=EntryType.SEASON_FEE_CHARGED,
                amount=Decimal("-100"),
                recorded_at=datetime(2026, 1, 1),
            )
        )
        session.commit()
    with get_session() as session:
        # An undone payment: the one row shape that points back into its
        # own table, and so the one whose restore depends on the order
        # rows are inserted in rather than the order tables are.
        session.add(
            LedgerEntryRow(
                id=club_id + 1,
                player_id=club_id,
                club_id=club_id,
                entry_type=EntryType.PAYMENT,
                amount=Decimal("100"),
                recorded_at=datetime(2026, 1, 1),
                reverses_entry_id=club_id,
            )
        )
        session.commit()

    dump_path = tmp_path / "neon_backup.json"
    try:
        backup_db.dump(dump_path)

        with get_session() as session:
            # The reversal first: it points at the other one.
            for entry_id in (club_id + 1, club_id):
                entry = session.get(LedgerEntryRow, entry_id)
                assert entry is not None
                session.delete(entry)
            session.commit()
            assert session.get(LedgerEntryRow, club_id) is None

        restore_db.restore(dump_path)

        with get_session() as session:
            restored = session.get(LedgerEntryRow, club_id)
            assert restored is not None
            assert restored.amount == Decimal("-100")
            undone = session.get(LedgerEntryRow, club_id + 1)
            assert undone is not None
            assert undone.reverses_entry_id == club_id, (
                "the row pointing back into its own table came back, link intact"
            )

            # The sequence-reset half: a fresh row with no explicit id
            # must not collide with the one just restored.
            fresh = LedgerEntryRow(
                player_id=club_id,
                club_id=club_id,
                entry_type=EntryType.SEASON_FEE_CHARGED,
                amount=Decimal("-1"),
                recorded_at=datetime(2026, 1, 1),
            )
            session.add(fresh)
            session.commit()
            assert fresh.id is not None
            assert fresh.id != club_id
    finally:
        with get_session() as session:
            session.query(LedgerEntryRow).filter(
                LedgerEntryRow.club_id == club_id
            ).delete(synchronize_session=False)
            session.query(ClubMemberRow).filter(
                ClubMemberRow.club_id == club_id
            ).delete(synchronize_session=False)
            session.query(PlayerRow).filter(PlayerRow.id == club_id).delete(
                synchronize_session=False
            )
            session.query(ClubRow).filter(ClubRow.id == club_id).delete(
                synchronize_session=False
            )
            session.commit()


def _rows_per_table(engine: Engine) -> dict[str, int]:
    """Every table the models define, not a hand-picked few. _counts above
    looks at five — which is exactly how an unseeded table's column type
    went unchecked until CI found one."""
    with engine.connect() as conn:
        return {
            table.name: conn.execute(select(func.count()).select_from(table)).scalar()
            or 0
            for table in Base.metadata.sorted_tables
        }


def test_every_table_survives_a_round_trip_including_binary_data(
    sqlite_db: Engine, tmp_path: Path
) -> None:
    """`problem_reports.image` is the one binary column and JSON has no
    bytes, so the dump has to encode them; without that, a database
    holding a single screenshot raises "Don't know how to back up a bytes"
    and writes nothing.

    The round trip above seeds most tables, not all of them, so this one
    seeds a row in **every** table and says so: a table added later that
    nobody gives
    a row here fails the first assertion, rather than quietly being the
    next column type nobody checked.
    """
    screenshot = bytes(range(256)) * 3  # every byte value, not just ASCII
    with Session(sqlite_db) as session:
        _seed(session)
        session.add(
            DropInRow(
                player_id=1,
                game_id=1,
                signed_up_at=datetime(2026, 8, 1),
                queued_at=datetime(2026, 7, 30),
            )
        )
        session.add(
            ProblemReportRow(
                id="shot",
                message="畫面壞了",
                image=screenshot,
                content_type="image/png",
                created_at=datetime(2026, 9, 15, 1),
            )
        )
        session.add(
            ErrorEventRow(
                occurred_at=datetime(2026, 10, 22, 1),
                method="POST",
                path="/absences",
                page="member.html",
                error_type="RuntimeError",
                message="boom",
                location="attendance.py:120 in record_absence",
            )
        )
        session.add(
            AuditEventRow(
                occurred_at=datetime(2026, 10, 22, 2),
                action="payment",
                actor_id=1,
                actor_name="管理員",
                club_id=1,
                club_name="測試",
                subject_name="成員甲",
                amount=Decimal("205"),
                detail=None,
            )
        )
        session.commit()
    before = _rows_per_table(sqlite_db)
    empty = [name for name, n in before.items() if n == 0]
    assert not empty, f"give these tables a row in this test: {empty}"

    dump_path = tmp_path / "backup.json"
    backup_db.dump(dump_path)
    with sqlite_db.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    restore_db.restore(dump_path)

    assert _rows_per_table(sqlite_db) == before
    with Session(sqlite_db) as session:
        report = session.get(ProblemReportRow, "shot")
        assert report is not None
        assert report.image == screenshot, "the picture comes back byte for byte"


def test_a_dump_from_before_the_queue_joined_drop_ins_keeps_the_queue(
    sqlite_db: Engine, tmp_path: Path
) -> None:
    """A backup from before migration c9d1e5f2a374 (one signup table) has
    `waitlist_entries` and a drop-in's `from_waitlist_at`. Restoring
    follows today's tables, so
    without translating the old shape every queued person would be
    skipped — lost by the script whose job is to lose nothing."""
    with Session(sqlite_db) as session:
        _seed(session)
    dump_path = tmp_path / "old.json"
    backup_db.dump(dump_path)
    data = json.loads(dump_path.read_text(encoding="utf-8"))
    data = {name: data[name] for name in CORE_TABLES}
    data["drop_ins"] = [
        {
            "id": 7,
            "player_id": 1,
            "game_id": 1,
            "signed_up_at": {"__datetime__": "2026-08-10T10:00:00"},
            "cancelled_at": None,
            "from_waitlist_at": {"__datetime__": "2026-08-09T10:00:00"},
            "absorbed_at": None,
            "covers_absence_id": None,
            "brought_by_player_id": None,
            "charged_amount": None,
        }
    ]
    data["waitlist_entries"] = [
        {
            "id": 3,
            "player_id": 2,
            "game_id": 2,
            "queued_at": {"__datetime__": "2026-08-11T09:00:00"},
            "brought_by_player_id": 1,
        }
    ]
    dump_path.write_text(json.dumps(data), encoding="utf-8")

    restore_db.restore(dump_path)

    with Session(sqlite_db) as session:
        rows = {r.player_id: r for r in session.query(DropInRow).all()}
        assert rows[1].status == "playing"
        assert rows[1].queued_at == datetime(2026, 8, 9, 10)
        queued = rows[2]
        assert (queued.status, queued.game_id, queued.brought_by_player_id) == (
            "queued",
            2,
            1,
        )
        assert queued.queued_at == datetime(2026, 8, 11, 9)
